"""Graceful background worker entrypoint for notification retries, SLA refresh, and trace flush."""

from __future__ import annotations

import asyncio
import contextlib
import logging
import signal
import sys

from app.api.container import ServiceContainer, build_default_container
from app.core.config import get_settings
from app.core.logging import APP_LOGGER_NAME, configure_logging
from app.infrastructure.observability import LangfuseCompatibleTracer
from app.models.phase8 import WorkerHeartbeatRecord

_worker_logger = logging.getLogger(f"{APP_LOGGER_NAME}.worker")


async def run_worker_iteration(container: ServiceContainer) -> dict[str, int]:
    """Execute one deterministic background sweep iteration (reusable in tests and daemon)."""
    retried = await container.notification_service.retry_pending_notifications(limit=50)
    wh_retried = await container.department_webhook_dispatcher.retry_due_deliveries(limit=50)
    refreshed_recs = await container.prioritization_service.refresh_recommendations(
        actor_id="background_worker",
    )
    flushed_traces = 0
    if isinstance(container.observability_tracer, LangfuseCompatibleTracer):
        flushed_traces = await container.observability_tracer.flush_async()
    container.ops_tracker.record_worker_heartbeat(status="healthy")
    snap = container.ops_tracker.snapshot()
    now = container.clock.now_utc()
    raw_iters = snap.get("worker_iterations", 1)
    prev_hb = await container.worker_heartbeat_repository.get_latest("default")
    prev_iters = prev_hb.iterations if prev_hb is not None else 0
    iters = max(prev_iters + 1, int(raw_iters) if isinstance(raw_iters, int) else 1)
    await container.worker_heartbeat_repository.upsert_heartbeat(
        WorkerHeartbeatRecord(
            worker_name="default",
            status="healthy",
            last_heartbeat=now,
            iterations=iters,
            notifications_retried=retried,
            recommendations_refreshed=len(refreshed_recs),
            updated_at=now,
        )
    )
    return {
        "notifications_retried": retried,
        "department_webhooks_retried": wh_retried,
        "recommendations_refreshed": len(refreshed_recs),
        "traces_flushed": flushed_traces,
    }


async def record_worker_error_heartbeat(container: ServiceContainer) -> None:
    """Persist degraded worker error heartbeat to PostgreSQL without crashing the loop."""
    now = container.clock.now_utc()
    container.ops_tracker.record_worker_heartbeat(status="error")
    try:
        prev_hb = await container.worker_heartbeat_repository.get_latest("default")
        prev_iters = prev_hb.iterations if prev_hb is not None else 0
        await container.worker_heartbeat_repository.upsert_heartbeat(
            WorkerHeartbeatRecord(
                worker_name="default",
                status="error",
                last_heartbeat=now,
                iterations=prev_iters + 1,
                notifications_retried=0,
                recommendations_refreshed=0,
                updated_at=now,
            )
        )
    except Exception as exc:  # pragma: no cover - defensive during DB outage
        _worker_logger.warning(
            "Failed persisting worker error heartbeat",
            extra={"context": {"error_type": type(exc).__name__}},
        )


async def run_worker_loop(*, interval_seconds: float = 30.0) -> None:
    """Run supervised worker loop until SIGTERM/SIGINT graceful shutdown."""
    settings = get_settings()
    configure_logging(level=settings.log_level, log_format=settings.log_format)
    container = build_default_container(settings)
    if container.database_manager is not None:
        container.database_manager.initialize()

    stop_event = asyncio.Event()
    loop = asyncio.get_running_loop()
    for sig in (signal.SIGINT, signal.SIGTERM):
        with contextlib.suppress(NotImplementedError):
            loop.add_signal_handler(sig, stop_event.set)

    _worker_logger.info("Started HackFusion background worker")
    try:
        while not stop_event.is_set():
            try:
                summary = await run_worker_iteration(container)
                _worker_logger.info("Completed background worker sweep", extra={"context": summary})
            except Exception as exc:
                await record_worker_error_heartbeat(container)
                _worker_logger.error(
                    "Background worker iteration failed",
                    extra={"context": {"error_type": type(exc).__name__}},
                )
            try:
                await asyncio.wait_for(stop_event.wait(), timeout=interval_seconds)
            except TimeoutError:
                continue
    finally:
        _worker_logger.info("Stopping HackFusion background worker gracefully")
        await container.aclose()


def main() -> int:
    """CLI entrypoint: python -m app.worker."""
    try:
        asyncio.run(run_worker_loop())
    except KeyboardInterrupt:
        return 0
    return 0


if __name__ == "__main__":
    sys.exit(main())
