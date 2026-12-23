"""System metadata and caller-context response schemas."""

from __future__ import annotations

from datetime import datetime

from pydantic import BaseModel

from app.models.enums import Environment, Language, Role


class ServiceMetaResponse(BaseModel):
    """Public non-sensitive platform capabilities and metadata."""

    service: str
    version: str
    environment: Environment
    phase: int
    supported_languages: list[Language]
    complaint_id_format: str
    observability_enabled: bool
    demo_mode_available: bool = False
    timestamp: datetime


class ActorContextResponse(BaseModel):
    """Masked representation of the authenticated caller's RBAC context."""

    actor_id: str
    role: Role
    is_confidential_masked: bool
    scopes: list[str]
