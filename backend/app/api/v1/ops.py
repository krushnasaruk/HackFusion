"""Operational health, provider readiness, and failure-monitoring endpoint."""

from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, Depends, Request

from app.api.dependencies import get_container, require_roles
from app.core.errors import AuthorizationError
from app.core.security import ActorContext
from app.models.enums import Role
from app.schemas.phase8 import OperationalStatusResponse

router = APIRouter(prefix="/ops", tags=["operations"])


@router.get("/status", response_model=OperationalStatusResponse)
async def get_operational_status(
    request: Request,
    actor: Annotated[
        ActorContext,
        Depends(require_roles(Role.SUPERVISOR, Role.ADMIN)),
    ],
) -> OperationalStatusResponse:
    """Return operational diagnostics for supervisors and admins without exposing secrets."""
    if (
        actor.role != Role.ADMIN
        and actor.department_code is not None
        and "ops:read" not in actor.scopes
    ):
        raise AuthorizationError(
            "Department-scoped accounts are not permitted to access global operational telemetry."
        )
    container = get_container(request)
    settings = container.settings
    db_health = await container.database_probe.check_health()
    failed_notifs = await container.notification_repository.count_failed()
    failed_webhooks = await container.webhook_event_repository.count_failed()
    telemetry = container.ops_tracker.snapshot()
    persisted_hb = await container.worker_heartbeat_repository.get_latest("default")
    if persisted_hb is not None:
        age_seconds = max(
            0.0,
            (container.clock.now_utc() - persisted_hb.last_heartbeat).total_seconds(),
        )
        is_stale = persisted_hb.status in {"healthy", "ok"} and age_seconds > 120.0
        telemetry["worker_status"] = "stale" if is_stale else persisted_hb.status
        telemetry["worker_stale"] = is_stale
        telemetry["worker_heartbeat_age_seconds"] = round(age_seconds, 2)
        telemetry["worker_last_heartbeat"] = persisted_hb.last_heartbeat.isoformat()
        telemetry["worker_iterations"] = persisted_hb.iterations

    return OperationalStatusResponse(
        environment=settings.environment.value,
        database_status=db_health.status.value,
        database_backend=db_health.backend,
        ai_provider=settings.ai_provider,
        embedding_provider=settings.embedding_provider,
        telegram_configured=settings.is_telegram_configured,
        whatsapp_provider=settings.whatsapp_provider,
        whatsapp_configured=settings.is_whatsapp_configured,
        langfuse_enabled=settings.langfuse_enabled,
        langfuse_configured=settings.is_langfuse_configured,
        notifications_enabled=settings.notifications_enabled,
        rate_limit_enabled=settings.rate_limit_enabled,
        failed_notifications_persisted=failed_notifs,
        failed_webhooks_persisted=failed_webhooks,
        telemetry=telemetry,
        readiness_warnings=list(settings.evaluate_production_readiness()),
        checked_at=container.clock.now_utc(),
    )
