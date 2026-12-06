"""Immutable audit event models enforcing AI_SYSTEM transparency requirements."""

from __future__ import annotations

import math
from datetime import UTC, datetime
from typing import Any
from uuid import UUID, uuid4

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from app.models.enums import ActorType
from app.models.ids import is_valid_complaint_id


class AuditEntry(BaseModel):
    """Auditable record of a user, system, or AI_SYSTEM action."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    audit_id: UUID = Field(default_factory=uuid4)
    complaint_id: str | None = None
    actor_type: ActorType
    actor_id: str
    action: str
    timestamp: datetime = Field(default_factory=lambda: datetime.now(UTC))
    reason: str | None = None
    component_id: str | None = None
    confidence: float | None = Field(default=None, ge=0.0, le=1.0)
    request_id: str | None = None
    metadata: dict[str, Any] = Field(default_factory=dict)

    @field_validator("actor_id", "action")
    @classmethod
    def _validate_non_empty_string(cls, value: str) -> str:
        stripped = value.strip()
        if not stripped:
            raise ValueError("Field must be a non-empty string.")
        return stripped

    @field_validator("complaint_id")
    @classmethod
    def _validate_complaint_id(cls, value: str | None) -> str | None:
        if value is None:
            return None
        if not is_valid_complaint_id(value):
            raise ValueError("complaint_id must follow canonical HF-YYYY-XXXXXXXX format.")
        return value

    @field_validator("timestamp")
    @classmethod
    def _validate_utc_timestamp(cls, value: datetime) -> datetime:
        if value.tzinfo is None or value.utcoffset() is None:
            raise ValueError("timestamp must be timezone-aware.")
        return value.astimezone(UTC)

    @field_validator("confidence")
    @classmethod
    def _validate_finite_confidence(cls, value: float | None) -> float | None:
        if value is not None and not math.isfinite(value):
            raise ValueError("confidence must be a finite number between 0.0 and 1.0.")
        return value

    @field_validator("reason", "component_id", "request_id")
    @classmethod
    def _normalize_optional_text(cls, value: str | None) -> str | None:
        if value is None:
            return None
        stripped = value.strip()
        return stripped if stripped else None

    @model_validator(mode="after")
    def _validate_ai_system_requirements(self) -> AuditEntry:
        if self.actor_type == ActorType.AI_SYSTEM:
            if not self.component_id:
                raise ValueError("AI_SYSTEM audit entries must specify a non-empty component_id.")
            if not self.reason:
                raise ValueError("AI_SYSTEM audit entries must include a non-empty reason.")
        return self
