"""Request and response schemas for policy evaluation and version management."""

from __future__ import annotations

from datetime import datetime
from typing import Any
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field

from app.models.enums import ActorType
from app.models.master_data import PolicyVersionRecord
from app.policy.models import DepartmentCandidate, PolicyAction, PolicyDecision


class PolicyEvaluateRequest(BaseModel):
    """Validated HTTP request to evaluate deterministic grievance policy."""

    model_config = ConfigDict(extra="forbid")

    complaint_id: str | None = None
    category_code: str | None = Field(default=None, max_length=64)
    subcategory_code: str | None = Field(default=None, max_length=64)
    jurisdiction: str | None = Field(default=None, max_length=128)
    taluka: str | None = Field(default=None, max_length=128)
    classification_confidence: float | None = Field(default=None, ge=0.0, le=1.0)
    requesting_component_id: str | None = Field(default=None, max_length=128)


class PolicyDecisionResponse(BaseModel):
    """Sanitized representation of a persisted deterministic policy decision."""

    decision_id: UUID
    complaint_id: str | None = None
    policy_version: str
    category_code: str | None = None
    subcategory_code: str | None = None
    jurisdiction: str | None = None
    taluka: str | None = None
    confidence_input: float | None = None
    confidence_threshold: float
    sla_days: int | None = None
    department_candidates: list[DepartmentCandidate]
    selected_department: DepartmentCandidate | None = None
    requires_human_review: bool
    identity_hiding_required: bool
    sensitive: bool
    auto_resolution_allowed: bool
    permitted_actions: list[PolicyAction]
    blocked_actions: list[PolicyAction]
    decision_reasons: list[str]
    identity_protection_applied: bool
    requested_by_actor_id: str
    requested_by_actor_type: ActorType
    requested_by_component_id: str | None = None
    evaluated_by_component: str
    created_at: datetime

    @classmethod
    def from_decision(cls, decision: PolicyDecision) -> PolicyDecisionResponse:
        """Convert domain PolicyDecision into an API response DTO without raw PII."""
        return cls(
            decision_id=decision.decision_id,
            complaint_id=decision.complaint_id,
            policy_version=decision.policy_version,
            category_code=decision.category_code,
            subcategory_code=decision.subcategory_code,
            jurisdiction=decision.jurisdiction,
            taluka=decision.taluka,
            confidence_input=decision.confidence_input,
            confidence_threshold=decision.confidence_threshold,
            sla_days=decision.sla_days,
            department_candidates=list(decision.department_candidates),
            selected_department=decision.selected_department,
            requires_human_review=decision.requires_human_review,
            identity_hiding_required=decision.identity_hiding_required,
            sensitive=decision.sensitive,
            auto_resolution_allowed=decision.auto_resolution_allowed,
            permitted_actions=list(decision.permitted_actions),
            blocked_actions=list(decision.blocked_actions),
            decision_reasons=list(decision.decision_reasons),
            identity_protection_applied=decision.identity_protection_applied,
            requested_by_actor_id=decision.requested_by_actor_id,
            requested_by_actor_type=decision.requested_by_actor_type,
            requested_by_component_id=decision.requested_by_component_id,
            evaluated_by_component=decision.evaluated_by_component,
            created_at=decision.created_at,
        )


class PolicyVersionCreateRequest(BaseModel):
    """Admin request to register a new immutable policy version."""

    model_config = ConfigDict(extra="forbid")

    version: str = Field(min_length=1, max_length=64)
    confidence_threshold: float = Field(gt=0.0, le=1.0)
    default_human_review: bool = True
    activate: bool = True


class PolicyVersionResponse(BaseModel):
    """Sanitized representation of a policy configuration version."""

    id: UUID
    version: str
    configuration: dict[str, Any]
    effective_at: datetime
    created_at: datetime
    created_by: str
    is_active: bool

    @classmethod
    def from_record(cls, record: PolicyVersionRecord) -> PolicyVersionResponse:
        """Convert PolicyVersionRecord into API DTO."""
        return cls(
            id=record.id,
            version=record.version,
            configuration=dict(record.configuration),
            effective_at=record.effective_at,
            created_at=record.created_at,
            created_by=record.created_by,
            is_active=record.is_active,
        )


class PolicyVersionListResponse(BaseModel):
    """Paginated policy versions listing."""

    items: list[PolicyVersionResponse]
    limit: int
    offset: int
    has_more: bool
