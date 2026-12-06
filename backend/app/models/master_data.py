"""Domain models for institutional categories, departments, mappings, and policies."""

from __future__ import annotations

import math
import re
from datetime import UTC, datetime
from typing import Any
from urllib.parse import urlparse
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from app.models.complaint import CategoryOption
from app.models.enums import Language

_MASTER_CODE_PATTERN = re.compile(r"^[a-z0-9][a-z0-9_-]{1,63}$")
_MOCK_WEBHOOK_SCHEMES = frozenset({"http", "https", "mock"})


def normalize_master_code(raw: str, *, field_name: str = "code") -> str:
    """Normalize and validate an institutional category, subcategory, or department code."""
    cleaned = raw.strip().lower()
    if not _MASTER_CODE_PATTERN.fullmatch(cleaned):
        raise ValueError(f"{field_name} must be 2..64 chars matching ^[a-z0-9][a-z0-9_-]{{1,63}}$.")
    return cleaned


def _ensure_utc(value: datetime) -> datetime:
    if value.tzinfo is None or value.utcoffset() is None:
        raise ValueError("Timestamps must be timezone-aware.")
    return value.astimezone(UTC)


class GrievanceCategoryRecord(BaseModel):
    """Authoritative institutional grievance category/subcategory record."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    id: UUID
    category_code: str
    category_name: str = Field(min_length=1, max_length=160)
    subcategory_code: str | None = None
    subcategory_name: str | None = Field(default=None, max_length=160)
    description: str = Field(default="", max_length=1000)
    is_sensitive: bool
    requires_identity_hiding: bool
    requires_human_review: bool
    auto_resolution_allowed: bool
    default_sla_days: int = Field(ge=1, le=365)
    is_active: bool = True
    source_version: str = Field(min_length=1, max_length=64)
    created_at: datetime
    updated_at: datetime

    @field_validator("category_code")
    @classmethod
    def _validate_category_code(cls, value: str) -> str:
        return normalize_master_code(value, field_name="category_code")

    @field_validator("subcategory_code")
    @classmethod
    def _validate_subcategory_code(cls, value: str | None) -> str | None:
        if value is None or not value.strip():
            return None
        return normalize_master_code(value, field_name="subcategory_code")

    @field_validator("category_name", "source_version")
    @classmethod
    def _validate_required_text(cls, value: str) -> str:
        cleaned = value.strip()
        if not cleaned:
            raise ValueError("Field cannot be blank.")
        return cleaned

    @field_validator("subcategory_name", "description")
    @classmethod
    def _clean_optional_text(cls, value: str | None) -> str | None:
        if value is None:
            return None
        cleaned = value.strip()
        return cleaned if cleaned else None

    @field_validator("created_at", "updated_at")
    @classmethod
    def _validate_timestamps(cls, value: datetime) -> datetime:
        return _ensure_utc(value)

    @model_validator(mode="after")
    def _enforce_policy_and_subcategory_invariants(self) -> GrievanceCategoryRecord:
        if self.description is None:
            object.__setattr__(self, "description", "")
        has_sub_code = self.subcategory_code is not None
        has_sub_name = self.subcategory_name is not None
        if has_sub_code != has_sub_name:
            raise ValueError(
                "subcategory_code and subcategory_name must both be provided or both omitted."
            )
        if self.is_sensitive:
            if not self.requires_human_review:
                raise ValueError("Sensitive categories must require human review.")
            if self.auto_resolution_allowed:
                raise ValueError("Sensitive categories cannot permit automatic resolution.")
        return self

    def to_category_option(self) -> CategoryOption:
        """Convert category into a display option for shared channel workflows."""
        code = self.subcategory_code or self.category_code
        label = (
            f"{self.category_name} — {self.subcategory_name}"
            if self.subcategory_name
            else self.category_name
        )
        return CategoryOption(
            code=code,
            labels={
                Language.EN: label,
                Language.HI: label,
                Language.MR: label,
            },
        )


class DepartmentRecord(BaseModel):
    """Institutional department directory record (metadata only; never invoked externally)."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    id: UUID
    department_code: str
    department_name: str = Field(min_length=1, max_length=160)
    description: str = Field(default="", max_length=1000)
    jurisdiction: str = Field(min_length=1, max_length=128)
    taluka: str | None = Field(default=None, max_length=128)
    is_active: bool = True
    contact_channel_metadata: dict[str, Any] = Field(default_factory=dict)
    mock_webhook_endpoint: str | None = Field(default=None, max_length=255)
    source_version: str = Field(min_length=1, max_length=64)
    created_at: datetime
    updated_at: datetime

    @field_validator("department_code")
    @classmethod
    def _validate_dept_code(cls, value: str) -> str:
        return normalize_master_code(value, field_name="department_code")

    @field_validator("department_name", "jurisdiction", "source_version")
    @classmethod
    def _validate_required_strings(cls, value: str) -> str:
        cleaned = value.strip()
        if not cleaned:
            raise ValueError("Field cannot be blank.")
        return cleaned

    @field_validator("taluka", "description")
    @classmethod
    def _clean_optional_strings(cls, value: str | None) -> str | None:
        if value is None:
            return None
        cleaned = value.strip()
        return cleaned if cleaned else None

    @field_validator("mock_webhook_endpoint")
    @classmethod
    def _validate_mock_webhook(cls, value: str | None) -> str | None:
        if value is None or not value.strip():
            return None
        cleaned = value.strip()
        parsed = urlparse(cleaned)
        if parsed.username or parsed.password:
            raise ValueError("Webhook metadata must not contain embedded credentials.")
        if cleaned.startswith("/"):
            return cleaned
        if parsed.scheme.lower() not in _MOCK_WEBHOOK_SCHEMES or not parsed.netloc:
            raise ValueError(
                "mock_webhook_endpoint must use http, https, or mock scheme (or relative path)."
            )
        return cleaned

    @field_validator("created_at", "updated_at")
    @classmethod
    def _validate_timestamps(cls, value: datetime) -> datetime:
        return _ensure_utc(value)

    @model_validator(mode="after")
    def _normalize_description(self) -> DepartmentRecord:
        if self.description is None:
            object.__setattr__(self, "description", "")
        return self


class CategoryDepartmentMappingRecord(BaseModel):
    """Deterministic mapping between an institutional category and department."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    id: UUID
    category_id: UUID
    department_id: UUID
    category_code: str
    subcategory_code: str | None = None
    department_code: str
    default_assignee: str | None = Field(default=None, max_length=160)
    priority: int = Field(default=100, ge=1, le=10000)
    is_primary: bool = False
    is_active: bool = True
    source_version: str = Field(min_length=1, max_length=64)
    created_at: datetime
    updated_at: datetime

    @field_validator("category_code", "department_code")
    @classmethod
    def _validate_codes(cls, value: str) -> str:
        return normalize_master_code(value)

    @field_validator("subcategory_code")
    @classmethod
    def _validate_subcode(cls, value: str | None) -> str | None:
        if value is None or not value.strip():
            return None
        return normalize_master_code(value, field_name="subcategory_code")

    @field_validator("default_assignee")
    @classmethod
    def _clean_assignee(cls, value: str | None) -> str | None:
        if value is None:
            return None
        cleaned = value.strip()
        return cleaned if cleaned else None

    @field_validator("source_version")
    @classmethod
    def _validate_source_version(cls, value: str) -> str:
        cleaned = value.strip()
        if not cleaned:
            raise ValueError("source_version cannot be empty.")
        return cleaned

    @field_validator("created_at", "updated_at")
    @classmethod
    def _validate_timestamps(cls, value: datetime) -> datetime:
        return _ensure_utc(value)


class PolicyVersionRecord(BaseModel):
    """Immutable versioned policy configuration snapshot."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    id: UUID
    version: str = Field(min_length=1, max_length=64)
    configuration: dict[str, Any]
    effective_at: datetime
    created_at: datetime
    created_by: str = Field(min_length=1, max_length=128)
    is_active: bool

    @field_validator("version", "created_by")
    @classmethod
    def _validate_non_blank(cls, value: str) -> str:
        cleaned = value.strip()
        if not cleaned:
            raise ValueError("Field cannot be blank.")
        return cleaned

    @field_validator("effective_at", "created_at")
    @classmethod
    def _validate_timestamps(cls, value: datetime) -> datetime:
        return _ensure_utc(value)

    @model_validator(mode="after")
    def _validate_configuration(self) -> PolicyVersionRecord:
        threshold = self.configuration.get("confidence_threshold")
        if (
            not isinstance(threshold, (int, float))
            or isinstance(threshold, bool)
            or not math.isfinite(float(threshold))
            or not (0.0 < float(threshold) <= 1.0)
        ):
            raise ValueError(
                "Policy configuration requires finite confidence_threshold in (0.0, 1.0]."
            )
        default_hr = self.configuration.get("default_human_review", True)
        if not isinstance(default_hr, bool):
            raise ValueError("Policy configuration default_human_review must be a boolean.")
        return self

    @property
    def confidence_threshold(self) -> float:
        """Return validated minimum confidence threshold for automated eligibility."""
        return float(self.configuration["confidence_threshold"])

    @property
    def default_human_review(self) -> bool:
        """Return whether fallback human review is enabled by this policy version."""
        return bool(self.configuration.get("default_human_review", True))


def departments_equal(a: DepartmentRecord, b: DepartmentRecord) -> bool:
    """Compare institutional department attributes ignoring surrogate ID and timestamps."""
    return (
        a.department_code == b.department_code
        and a.department_name == b.department_name
        and a.description == b.description
        and a.jurisdiction == b.jurisdiction
        and a.taluka == b.taluka
        and a.is_active == b.is_active
        and a.contact_channel_metadata == b.contact_channel_metadata
        and a.mock_webhook_endpoint == b.mock_webhook_endpoint
    )


def categories_equal(a: GrievanceCategoryRecord, b: GrievanceCategoryRecord) -> bool:
    """Compare institutional category attributes ignoring surrogate ID and timestamps."""
    return (
        a.category_code == b.category_code
        and a.category_name == b.category_name
        and a.subcategory_code == b.subcategory_code
        and a.subcategory_name == b.subcategory_name
        and a.description == b.description
        and a.is_sensitive == b.is_sensitive
        and a.requires_identity_hiding == b.requires_identity_hiding
        and a.requires_human_review == b.requires_human_review
        and a.auto_resolution_allowed == b.auto_resolution_allowed
        and a.default_sla_days == b.default_sla_days
        and a.is_active == b.is_active
    )


def mappings_equal(
    a: CategoryDepartmentMappingRecord,
    b: CategoryDepartmentMappingRecord,
) -> bool:
    """Compare category-department mapping attributes ignoring surrogate ID and timestamps."""
    return (
        a.default_assignee == b.default_assignee
        and a.priority == b.priority
        and a.is_primary == b.is_primary
        and a.is_active == b.is_active
    )
