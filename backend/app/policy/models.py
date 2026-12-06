"""Typed Pydantic schemas and safety invariants for the deterministic policy engine."""

from __future__ import annotations

import math
from datetime import UTC, datetime
from enum import StrEnum
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from app.core.security import mask_identifier
from app.models.enums import ActorType, Role
from app.models.ids import is_valid_complaint_id

DETERMINISTIC_POLICY_COMPONENT_ID = "deterministic_policy_engine"


class PolicyAction(StrEnum):
    """Permitted or blocked downstream workflow actions evaluated by the policy engine."""

    ROUTE_TO_DEPARTMENT = "route_to_department"
    REQUEST_HUMAN_REVIEW = "request_human_review"
    MASK_IDENTITY = "mask_identity"
    APPLY_SLA = "apply_sla"
    ALLOW_AUTO_RESOLUTION = "allow_auto_resolution"
    AUTO_CLOSE_COMPLAINT = "auto_close_complaint"
    AUTO_REJECT_COMPLAINT = "auto_reject_complaint"
    AUTO_ROUTE_DEPARTMENT = "auto_route_department"


def apply_identity_hiding_policy(
    raw_identifier: str | None,
    *,
    identity_hiding_required: bool,
    caller_role: Role | None = None,
) -> str | None:
    """Apply configured identity hiding without claiming absolute anonymity.

    Non-privileged roles and agent/log summaries receive a masked reference when
    identity hiding is active; explicit audit/supervisor/admin oversight remains
    governed by institutional RBAC controls.
    """
    if raw_identifier is None:
        return None
    cleaned = raw_identifier.strip()
    if not cleaned:
        return None
    if not identity_hiding_required:
        return cleaned
    if caller_role in {Role.ADMIN, Role.SUPERVISOR}:
        return mask_identifier(cleaned, visible_tail=4)
    return mask_identifier(cleaned, visible_tail=2)


class DepartmentCandidate(BaseModel):
    """Eligible department candidate ordered deterministically."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    department_code: str
    department_name: str
    jurisdiction: str
    taluka: str | None = None
    default_assignee: str | None = None
    priority: int
    is_primary: bool


class PolicyEvaluationInput(BaseModel):
    """Structured grievance context submitted for deterministic policy evaluation."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    complaint_id: str | None = None
    category_code: str | None = Field(default=None, max_length=64)
    subcategory_code: str | None = Field(default=None, max_length=64)
    jurisdiction: str | None = Field(default=None, max_length=128)
    taluka: str | None = Field(default=None, max_length=128)
    classification_confidence: float | None = Field(default=None, ge=0.0, le=1.0)
    requested_by_actor_id: str = Field(default="system:policy_caller", min_length=1, max_length=128)
    requested_by_actor_type: ActorType = ActorType.SYSTEM
    requested_by_component_id: str | None = Field(default=None, max_length=128)
    protected_identity_ref: str | None = Field(default=None, max_length=128)

    @field_validator("complaint_id")
    @classmethod
    def _validate_complaint_id(cls, value: str | None) -> str | None:
        if value is None:
            return None
        cleaned = value.strip().upper()
        if not is_valid_complaint_id(cleaned):
            raise ValueError("complaint_id must follow canonical HF-YYYY-XXXXXXXX format.")
        return cleaned

    @field_validator("classification_confidence")
    @classmethod
    def _validate_finite_confidence(cls, value: float | None) -> float | None:
        if value is not None and not math.isfinite(value):
            raise ValueError("classification_confidence must be finite.")
        return value

    @field_validator(
        "category_code",
        "subcategory_code",
        "jurisdiction",
        "taluka",
        "requested_by_component_id",
        "protected_identity_ref",
    )
    @classmethod
    def _clean_optional_text(cls, value: str | None) -> str | None:
        if value is None:
            return None
        cleaned = value.strip()
        return cleaned if cleaned else None

    @field_validator("requested_by_actor_id")
    @classmethod
    def _clean_actor_id(cls, value: str) -> str:
        cleaned = value.strip()
        if not cleaned:
            raise ValueError("requested_by_actor_id cannot be blank.")
        return cleaned


class PolicyDecision(BaseModel):
    """Authoritative, immutable policy evaluation decision returned to callers and agents."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    decision_id: UUID
    complaint_id: str | None = None
    policy_version: str
    category_code: str | None = None
    subcategory_code: str | None = None
    jurisdiction: str | None = None
    taluka: str | None = None
    confidence_input: float | None = Field(default=None, ge=0.0, le=1.0)
    confidence_threshold: float = Field(gt=0.0, le=1.0)
    sla_days: int | None = None
    department_candidates: tuple[DepartmentCandidate, ...] = ()
    selected_department: DepartmentCandidate | None = None
    requires_human_review: bool
    identity_hiding_required: bool
    sensitive: bool
    auto_resolution_allowed: bool
    permitted_actions: tuple[PolicyAction, ...]
    blocked_actions: tuple[PolicyAction, ...]
    decision_reasons: tuple[str, ...]
    identity_protection_applied: bool = False
    protected_identity_preview: str | None = None
    requested_by_actor_id: str
    requested_by_actor_type: ActorType
    requested_by_component_id: str | None = None
    evaluated_by_component: str = DETERMINISTIC_POLICY_COMPONENT_ID
    created_at: datetime

    @field_validator("created_at")
    @classmethod
    def _ensure_utc(cls, value: datetime) -> datetime:
        if value.tzinfo is None or value.utcoffset() is None:
            raise ValueError("created_at must be timezone-aware.")
        return value.astimezone(UTC)

    @model_validator(mode="after")
    def _enforce_non_negotiable_safety_invariants(self) -> PolicyDecision:
        if PolicyAction.AUTO_REJECT_COMPLAINT in self.permitted_actions:
            raise ValueError("AUTO_REJECT_COMPLAINT can never be a permitted action.")
        if PolicyAction.AUTO_REJECT_COMPLAINT not in self.blocked_actions:
            raise ValueError("AUTO_REJECT_COMPLAINT must always be listed in blocked_actions.")
        if self.sensitive:
            if not self.requires_human_review:
                raise ValueError("Sensitive decisions must require human review.")
            if self.auto_resolution_allowed:
                raise ValueError("Sensitive decisions cannot permit auto resolution.")
        if not self.auto_resolution_allowed and (
            PolicyAction.AUTO_CLOSE_COMPLAINT in self.permitted_actions
            or PolicyAction.ALLOW_AUTO_RESOLUTION in self.permitted_actions
        ):
            raise ValueError(
                "Auto resolution actions cannot be permitted when auto_resolution_allowed is False."
            )
        return self
