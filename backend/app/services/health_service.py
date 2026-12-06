"""Service orchestrating sanitized health and readiness checks."""

from __future__ import annotations

from app.core.config import Settings
from app.core.errors import ServiceUnavailableError
from app.interfaces.clock import Clock
from app.interfaces.database import DatabaseProbe
from app.models.enums import HealthStatus
from app.schemas.health import (
    ComponentReadinessSchema,
    HealthResponse,
    ReadinessResponse,
)


class HealthService:
    """Coordinate application health and dependency readiness probes."""

    def __init__(
        self,
        *,
        settings: Settings,
        clock: Clock,
        database_probe: DatabaseProbe,
    ) -> None:
        self._settings = settings
        self._clock = clock
        self._database_probe = database_probe

    def get_health(self) -> HealthResponse:
        """Return basic application health without exposing secrets or internals."""
        return HealthResponse(
            status=HealthStatus.OK,
            service=self._settings.app_name,
            version=self._settings.app_version,
            environment=self._settings.environment,
        )

    async def check_readiness(self) -> ReadinessResponse:
        """Evaluate wired dependencies and raise 503 if any critical check fails."""
        db_result = await self._database_probe.check_health()
        checks = {
            "database": ComponentReadinessSchema(status=db_result.status),
        }
        if db_result.status == HealthStatus.UNHEALTHY:
            raise ServiceUnavailableError(
                message="One or more backing dependencies are unavailable.",
                details={"checks": {"database": {"status": db_result.status.value}}},
            )
        return ReadinessResponse(
            status=db_result.status,
            checks=checks,
            timestamp=self._clock.now_utc(),
        )
