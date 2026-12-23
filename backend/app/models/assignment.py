"""Domain models for department officer directory, workload tracking, and assignment history."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any
from uuid import UUID, uuid4

from pydantic import BaseModel, ConfigDict, Field, field_validator

from app.models.enums import ActorType, AssignmentSource, RoutingStatus
from app.models.master_data import normalize_master_code


def _ensure_utc(value: datetime) -> datetime:
    if value.tzinfo is None or value.utcoffset() is None:
        raise ValueError("Timestamps must be timezone-aware.")
    return value.astimezone(UTC)


class DepartmentOfficerRecord(BaseModel):
    """Institutional officer directory entry scoped to one department."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    id: UUID = Field(default_factory=uuid4)
    officer_id: str = Field(min_length=2, max_length=128)
    display_name: str = Field(min_length=1, max_length=160)
    department_code: str
    jurisdiction: str | None = Field(default=None, max_length=128)
    taluka: str | None = Field(default=None, max_length=128)
    category_specializations: tuple[str, ...] = ()
    is_supervisor: bool = False
    is_active: bool = True
    is_available: bool = True
    max_active_workload: int = Field(default=10, ge=1, le=500)
    source_version: str = Field(default="synthetic-demo-v1", min_length=1, max_length=64)
    created_at: datetime
    updated_at: datetime

    @field_validator("officer_id", "display_name", "source_version")
    @classmethod
    def _validate_non_empty(cls, value: str) -> str:
        cleaned = value.strip()
        if not cleaned:
            raise ValueError("Field cannot be blank.")
        return cleaned

    @field_validator("department_code")
    @classmethod
    def _validate_department_code(cls, value: str) -> str:
        return normalize_master_code(value, field_name="department_code")

    @field_validator("category_specializations")
    @classmethod
    def _normalize_specializations(cls, value: tuple[str, ...]) -> tuple[str, ...]:
        cleaned: list[str] = []
        for item in value:
            norm = item.strip().lower()
            if norm and norm not in cleaned:
                cleaned.append(norm)
        return tuple(cleaned)

    @field_validator("created_at", "updated_at")
    @classmethod
    def _validate_timestamps(cls, value: datetime) -> datetime:
        return _ensure_utc(value)


class OfficerWorkloadSummary(BaseModel):
    """Live workload telemetry computed from persistent unresolved complaints."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    officer: DepartmentOfficerRecord
    active_complaint_count: int = Field(ge=0)
    pending_complaint_count: int = Field(ge=0)
    overdue_complaint_count: int = Field(ge=0)
    urgent_complaint_count: int = Field(ge=0)
    utilization_ratio: float = Field(ge=0.0)
    is_at_capacity: bool


class DepartmentWorkloadSummary(BaseModel):
    """Real-time department-wide queue, officer, and capacity indicators."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    department_code: str
    department_name: str
    is_active: bool
    total_active_complaints: int = Field(ge=0)
    awaiting_officer_count: int = Field(ge=0)
    overdue_count: int = Field(ge=0)
    urgent_count: int = Field(ge=0)
    active_officers_count: int = Field(ge=0)
    available_officers_count: int = Field(ge=0)
    total_capacity: int = Field(ge=0)
    available_capacity: int = Field(ge=0)
    workload_imbalance_detected: bool = False


class ComplaintAssignmentRecord(BaseModel):
    """Immutable durable assignment/reassignment/unassignment history record."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    assignment_id: UUID = Field(default_factory=uuid4)
    complaint_id: str = Field(min_length=1, max_length=16)
    previous_department_code: str | None = Field(default=None, max_length=64)
    new_department_code: str | None = Field(default=None, max_length=64)
    previous_officer_id: str | None = Field(default=None, max_length=128)
    new_officer_id: str | None = Field(default=None, max_length=128)
    assignment_source: AssignmentSource
    routing_status: RoutingStatus
    reason: str = Field(min_length=1, max_length=2000)
    internal_remark: str | None = Field(default=None, max_length=2000)
    actor_type: ActorType
    actor_id: str = Field(min_length=1, max_length=128)
    policy_decision_id: UUID | None = None
    idempotency_key: str | None = Field(default=None, max_length=160)
    metadata: dict[str, Any] = Field(default_factory=dict)
    created_at: datetime

    @field_validator("created_at")
    @classmethod
    def _validate_created_at(cls, value: datetime) -> datetime:
        return _ensure_utc(value)
