"""Complaint domain models and temporary Phase 2 category catalogue."""

from __future__ import annotations

import re
from datetime import UTC, datetime

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from app.models.enums import (
    Channel,
    ComplaintStatus,
    Language,
    RoutingStatus,
    SentimentLabel,
    UrgencyLevel,
)
from app.models.ids import is_valid_complaint_id

_CATEGORY_CODE_PATTERN = re.compile(r"^[a-z0-9][a-z0-9_-]{1,63}$")


class CategoryOption(BaseModel):
    """Configured grievance category option with localized labels."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    code: str
    labels: dict[Language, str]
    subcategory_code: str | None = None

    @field_validator("code")
    @classmethod
    def _validate_code(cls, value: str) -> str:
        stripped = value.strip().lower()
        if not _CATEGORY_CODE_PATTERN.fullmatch(stripped):
            raise ValueError("Category code must match ^[a-z0-9_]{2,40}$.")
        return stripped

    @field_validator("subcategory_code")
    @classmethod
    def _validate_subcategory_code(cls, value: str | None) -> str | None:
        if value is None:
            return None
        stripped = value.strip().lower()
        if not stripped:
            return None
        if not _CATEGORY_CODE_PATTERN.fullmatch(stripped):
            raise ValueError("Subcategory code must match ^[a-z0-9][a-z0-9_-]{1,63}$.")
        return stripped

    @field_validator("labels")
    @classmethod
    def _validate_labels(cls, labels: dict[Language, str]) -> dict[Language, str]:
        cleaned: dict[Language, str] = {}
        for lang in (Language.EN, Language.HI, Language.MR):
            label = labels.get(lang, "").strip()
            if not label:
                raise ValueError(f"Category label for language '{lang.value}' must be non-empty.")
            cleaned[lang] = label
        return cleaned

    def label_for(self, language: Language) -> str:
        """Return localized category label for the requested language."""
        return self.labels[language]


# Temporary Phase 2 category catalogue; authoritative institutional categories
# will replace this configurable list in a dedicated future phase.
TEMPORARY_CATEGORY_CATALOGUE: tuple[CategoryOption, ...] = (
    CategoryOption(
        code="academic_support",
        labels={
            Language.EN: "Academic & Classes",
            Language.HI: "शैक्षणिक और कक्षाएं",
            Language.MR: "शैक्षणिक व वर्ग",
        },
    ),
    CategoryOption(
        code="facilities_maintenance",
        labels={
            Language.EN: "Facilities & Maintenance",
            Language.HI: "सुविधाएं और रखरखाव",
            Language.MR: "सुविधा व देखभाल",
        },
    ),
    CategoryOption(
        code="hostel_dining",
        labels={
            Language.EN: "Hostel & Dining",
            Language.HI: "छात्रावास और भोजन",
            Language.MR: "वसतिगृह व भोजन",
        },
    ),
    CategoryOption(
        code="administration_records",
        labels={
            Language.EN: "Administration & Records",
            Language.HI: "प्रशासन और अभिलेख",
            Language.MR: "प्रशासन व कागदपत्रे",
        },
    ),
    CategoryOption(
        code="other_general",
        labels={
            Language.EN: "Other / General",
            Language.HI: "अन्य / सामान्य",
            Language.MR: "इतर / सामान्य",
        },
    ),
)


class ComplaintRecord(BaseModel):
    """Immutable canonical complaint record created after explicit submitter confirmation."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    complaint_id: str
    originating_channel: Channel
    channel_user_ref: str = Field(min_length=1, max_length=128)
    # Channel identities (e.g. Telegram IDs) are unverified platform references,
    # never authoritative proof of institutional student identity.
    channel_identity_verified: bool = False
    language: Language
    category_code: str
    category_label: str
    description: str
    location: str
    urgency: UrgencyLevel
    status: ComplaintStatus = ComplaintStatus.AWAITING_REVIEW
    confirmed_by_submitter: bool = True
    idempotency_key: str | None = None
    assigned_department_code: str | None = None
    assigned_officer_id: str | None = None
    assigned_at: datetime | None = None
    routing_status: RoutingStatus = RoutingStatus.PENDING_ROUTING
    routing_failure_reason: str | None = None
    version: int = Field(default=1, ge=1)
    resolution_summary: str | None = None
    resolution_proposed_by: str | None = None
    resolution_proposed_at: datetime | None = None
    citizen_resolution_confirmed_at: datetime | None = None
    dispute_count: int = Field(default=0, ge=0)
    last_disputed_at: datetime | None = None
    last_dispute_reason: str | None = None
    sentiment_label: SentimentLabel | None = None
    sentiment_confidence: float | None = Field(default=None, ge=0.0, le=1.0)
    sentiment_provider: str | None = None
    sentiment_analyzed_at: datetime | None = None
    created_at: datetime
    updated_at: datetime

    @field_validator("complaint_id")
    @classmethod
    def _validate_complaint_id(cls, value: str) -> str:
        if not is_valid_complaint_id(value):
            raise ValueError("complaint_id must match canonical HF-YYYY-XXXXXXXX format.")
        return value

    @field_validator(
        "channel_user_ref", "category_code", "category_label", "description", "location"
    )
    @classmethod
    def _validate_non_empty(cls, value: str) -> str:
        stripped = value.strip()
        if not stripped:
            raise ValueError("Field must be a non-empty string.")
        return stripped

    @field_validator("created_at", "updated_at")
    @classmethod
    def _validate_utc_timestamps(cls, value: datetime) -> datetime:
        if value.tzinfo is None or value.utcoffset() is None:
            raise ValueError("Timestamps must be timezone-aware.")
        return value.astimezone(UTC)

    @field_validator(
        "assigned_at",
        "resolution_proposed_at",
        "citizen_resolution_confirmed_at",
        "last_disputed_at",
        "sentiment_analyzed_at",
    )
    @classmethod
    def _validate_optional_utc_timestamps(cls, value: datetime | None) -> datetime | None:
        if value is None:
            return None
        if value.tzinfo is None or value.utcoffset() is None:
            raise ValueError("Optional timestamps must be timezone-aware when supplied.")
        return value.astimezone(UTC)

    @model_validator(mode="after")
    def _enforce_confirmation_invariant(self) -> ComplaintRecord:
        if not self.confirmed_by_submitter:
            raise ValueError(
                "Complaints cannot be created without explicit submitter confirmation."
            )
        return self
