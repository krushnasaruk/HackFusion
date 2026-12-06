"""Health and readiness response schemas free of internal system leaks."""

from __future__ import annotations

from datetime import datetime

from pydantic import BaseModel

from app.models.enums import Environment, HealthStatus


class HealthResponse(BaseModel):
    """Public health status response for GET /health and GET /api/v1/health."""

    status: HealthStatus
    service: str
    version: str
    environment: Environment


class ComponentReadinessSchema(BaseModel):
    """Sanitized readiness status for an individual dependency."""

    status: HealthStatus


class ReadinessResponse(BaseModel):
    """Aggregated readiness payload across wired infrastructure probes."""

    status: HealthStatus
    checks: dict[str, ComponentReadinessSchema]
    timestamp: datetime
