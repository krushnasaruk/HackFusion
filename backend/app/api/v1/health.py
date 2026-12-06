"""Health and readiness endpoints without secret or internal-detail leakage."""

from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, Depends

from app.api.dependencies import get_health_service
from app.schemas.health import HealthResponse, ReadinessResponse
from app.services.health_service import HealthService

router = APIRouter(prefix="/health", tags=["health"])


@router.get("", response_model=HealthResponse)
async def health_check(
    health_service: Annotated[HealthService, Depends(get_health_service)],
) -> HealthResponse:
    """Return application status, version, and environment."""
    return health_service.get_health()


@router.get("/ready", response_model=ReadinessResponse)
async def readiness_check(
    health_service: Annotated[HealthService, Depends(get_health_service)],
) -> ReadinessResponse:
    """Evaluate backing dependencies before accepting traffic."""
    return await health_service.check_readiness()
