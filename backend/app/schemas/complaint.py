"""Channel-agnostic request and response schemas for grievance submission and status."""

from __future__ import annotations

from datetime import datetime

from pydantic import BaseModel, ConfigDict, Field

from app.models.complaint import ComplaintRecord
from app.models.enums import Channel, ComplaintStatus, Language, UrgencyLevel


class ComplaintCreateRequest(BaseModel):
    """Validated grievance creation request shared across channels."""

    model_config = ConfigDict(extra="forbid")

    originating_channel: Channel
    channel_user_ref: str = Field(min_length=1, max_length=128)
    language: Language
    category_code: str = Field(min_length=1, max_length=64)
    subcategory_code: str | None = Field(default=None, max_length=64)
    description: str = Field(min_length=1, max_length=5000)
    location: str = Field(min_length=1, max_length=500)
    urgency: UrgencyLevel
    confirmed_by_submitter: bool
    idempotency_key: str | None = Field(default=None, max_length=128)
    ai_decision_id: str | None = Field(default=None, max_length=64)
    classification_confidence: float | None = Field(default=None, ge=0.0, le=1.0)
    original_message: str | None = Field(default=None, max_length=5000)


class ComplaintResponse(BaseModel):
    """Sanitized representation of a persisted grievance record."""

    complaint_id: str
    originating_channel: Channel
    language: Language
    category_code: str
    category_label: str
    description: str
    location: str
    urgency: UrgencyLevel
    status: ComplaintStatus
    created_at: datetime
    updated_at: datetime

    @classmethod
    def from_record(cls, record: ComplaintRecord) -> ComplaintResponse:
        """Convert domain ComplaintRecord to public response schema."""
        return cls(
            complaint_id=record.complaint_id,
            originating_channel=record.originating_channel,
            language=record.language,
            category_code=record.category_code,
            category_label=record.category_label,
            description=record.description,
            location=record.location,
            urgency=record.urgency,
            status=record.status,
            created_at=record.created_at,
            updated_at=record.updated_at,
        )


class ComplaintStatusSummary(BaseModel):
    """Compact grievance status summary used by /status and status queries."""

    complaint_id: str
    originating_channel: Channel
    language: Language
    category_code: str
    category_label: str
    urgency: UrgencyLevel
    status: ComplaintStatus
    created_at: datetime
    updated_at: datetime

    @classmethod
    def from_record(cls, record: ComplaintRecord) -> ComplaintStatusSummary:
        """Convert domain ComplaintRecord into status summary without full text."""
        return cls(
            complaint_id=record.complaint_id,
            originating_channel=record.originating_channel,
            language=record.language,
            category_code=record.category_code,
            category_label=record.category_label,
            urgency=record.urgency,
            status=record.status,
            created_at=record.created_at,
            updated_at=record.updated_at,
        )


class ComplaintListResponse(BaseModel):
    """Collection of status summaries belonging to a scoped caller."""

    items: list[ComplaintStatusSummary]
