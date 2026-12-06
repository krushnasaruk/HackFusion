"""Thread-safe operational counters and sanitized failure tracking for ops health."""

from __future__ import annotations

import threading
from collections import deque
from dataclasses import dataclass
from datetime import UTC, datetime


@dataclass(frozen=True, slots=True)
class SanitizedFailureRecord:
    """Sanitized failure event excluding secrets, raw grievances, and PII."""

    category: str
    error_code: str
    timestamp: datetime


class OperationalMetricsTracker:
    """In-process telemetry accumulator powering /api/v1/ops/status."""

    def __init__(self, *, max_recent: int = 50) -> None:
        self._lock = threading.Lock()
        self._ai_failures = 0
        self._notification_failures = 0
        self._webhook_failures = 0
        self._sla_prediction_failures = 0
        self._embedding_failures = 0
        self._retrieval_failures = 0
        self._worker_status = "not_started"
        self._worker_last_heartbeat: datetime | None = None
        self._worker_iterations = 0
        self._recent_failures: deque[SanitizedFailureRecord] = deque(maxlen=max(max_recent, 10))

    def _push_failure(self, category: str, error_code: str) -> None:
        self._recent_failures.append(
            SanitizedFailureRecord(
                category=category,
                error_code=error_code.strip()[:64] or "unknown_error",
                timestamp=datetime.now(UTC),
            )
        )

    def record_ai_failure(self, error_code: str = "ai_error") -> None:
        """Increment AI failure counter safely."""
        with self._lock:
            self._ai_failures += 1
            self._push_failure("ai", error_code)

    def record_notification_failure(self, error_code: str = "notification_error") -> None:
        """Increment notification delivery failure counter safely."""
        with self._lock:
            self._notification_failures += 1
            self._push_failure("notification", error_code)

    def record_webhook_failure(self, error_code: str = "webhook_error") -> None:
        """Increment webhook processing failure counter safely."""
        with self._lock:
            self._webhook_failures += 1
            self._push_failure("webhook", error_code)

    def record_sla_prediction_failure(self, error_code: str = "sla_prediction_error") -> None:
        """Increment SLA prediction failure counter safely."""
        with self._lock:
            self._sla_prediction_failures += 1
            self._push_failure("sla_prediction", error_code)

    def record_embedding_failure(self, error_code: str = "embedding_error") -> None:
        """Increment embedding provider failure counter safely."""
        with self._lock:
            self._embedding_failures += 1
            self._push_failure("embedding", error_code)

    def record_retrieval_failure(self, error_code: str = "retrieval_error") -> None:
        """Increment retrieval failure counter safely."""
        with self._lock:
            self._retrieval_failures += 1
            self._push_failure("retrieval", error_code)

    def record_worker_heartbeat(self, *, status: str = "healthy") -> None:
        """Update background worker status and UTC heartbeat timestamp."""
        with self._lock:
            self._worker_status = status.strip()[:32] or "healthy"
            self._worker_last_heartbeat = datetime.now(UTC)
            self._worker_iterations += 1

    def snapshot(self) -> dict[str, object]:
        """Return immutable operational health and failure summary."""
        with self._lock:
            return {
                "ai_failures": self._ai_failures,
                "notification_failures": self._notification_failures,
                "webhook_failures": self._webhook_failures,
                "sla_prediction_failures": self._sla_prediction_failures,
                "embedding_failures": self._embedding_failures,
                "retrieval_failures": self._retrieval_failures,
                "worker_status": self._worker_status,
                "worker_last_heartbeat": (
                    self._worker_last_heartbeat.isoformat()
                    if self._worker_last_heartbeat is not None
                    else None
                ),
                "worker_iterations": self._worker_iterations,
                "recent_failures": [
                    {
                        "category": item.category,
                        "error_code": item.error_code,
                        "timestamp": item.timestamp.isoformat(),
                    }
                    for item in self._recent_failures
                ],
            }
