"""Domain models for Phase 8 communications, webhooks, notifications, and real-time events."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any
from uuid import UUID, uuid4

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from app.models.enums import (
    ActorType,
    Channel,
    CommunicationEntryType,
    CommunicationVisibility,
    Language,
    NotificationChannel,
    NotificationDeliveryStatus,
    NotificationEventType,
    Role,
    WebhookProcessingStatus,
)
from app.models.ids import is_valid_complaint_id


def _ensure_utc(value: datetime) -> datetime:
    if value.tzinfo is None or value.utcoffset() is None:
        raise ValueError("Timestamps must be timezone-aware.")
    return value.astimezone(UTC)


def _ensure_optional_utc(value: datetime | None) -> datetime | None:
    if value is None:
        return None
    return _ensure_utc(value)


class ComplaintCommunicationRecord(BaseModel):
    """Durable communication entry attached to a complaint (note, clarification, dispute)."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    id: UUID = Field(default_factory=uuid4)
    complaint_id: str
    entry_type: CommunicationEntryType
    visibility: CommunicationVisibility
    author_actor_type: ActorType
    author_actor_id: str = Field(min_length=1, max_length=128)
    body: str = Field(min_length=1, max_length=4000)
    metadata: dict[str, Any] = Field(default_factory=dict)
    created_at: datetime

    @field_validator("complaint_id")
    @classmethod
    def _validate_complaint_id(cls, value: str) -> str:
        cleaned = value.strip().upper()
        if not is_valid_complaint_id(cleaned):
            raise ValueError("complaint_id must follow canonical HF-YYYY-XXXXXXXX format.")
        return cleaned

    @field_validator("author_actor_id", "body")
    @classmethod
    def _validate_non_empty(cls, value: str) -> str:
        stripped = value.strip()
        if not stripped:
            raise ValueError("Field must be a non-empty string.")
        return stripped

    @field_validator("created_at")
    @classmethod
    def _validate_created_at(cls, value: datetime) -> datetime:
        return _ensure_utc(value)

    @model_validator(mode="after")
    def _enforce_staff_note_visibility(self) -> ComplaintCommunicationRecord:
        if (
            self.entry_type
            in {CommunicationEntryType.INTERNAL_NOTE, CommunicationEntryType.ESCALATION_NOTE}
            and self.visibility != CommunicationVisibility.STAFF_ONLY
        ):
            raise ValueError("Internal and escalation notes must remain staff_only.")
        return self


class WebhookEventRecord(BaseModel):
    """Idempotent tracking record for external webhook payloads."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    id: UUID = Field(default_factory=uuid4)
    channel: Channel
    external_message_id: str = Field(min_length=1, max_length=160)
    event_kind: str = Field(min_length=1, max_length=32)
    channel_user_key_masked: str = Field(min_length=1, max_length=128)
    payload_hash: str = Field(min_length=16, max_length=64)
    processing_status: WebhookProcessingStatus
    complaint_id: str | None = None
    error_code: str | None = None
    received_at: datetime
    processed_at: datetime | None = None

    @field_validator("received_at")
    @classmethod
    def _validate_received(cls, value: datetime) -> datetime:
        return _ensure_utc(value)

    @field_validator("processed_at")
    @classmethod
    def _validate_processed(cls, value: datetime | None) -> datetime | None:
        return _ensure_optional_utc(value)


class NotificationRecord(BaseModel):
    """Unified channel-independent notification delivery record."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    notification_id: UUID = Field(default_factory=uuid4)
    complaint_id: str | None = None
    recipient_channel: NotificationChannel
    recipient_user_ref: str = Field(min_length=1, max_length=128)
    event_type: NotificationEventType
    template_key: str = Field(min_length=1, max_length=64)
    language: Language = Language.EN
    subject: str = Field(min_length=1, max_length=240)
    body: str = Field(min_length=1, max_length=4000)
    is_sensitive_redacted: bool = False
    delivery_status: NotificationDeliveryStatus = NotificationDeliveryStatus.PENDING
    attempt_count: int = Field(default=0, ge=0)
    max_attempts: int = Field(default=3, ge=1)
    idempotency_key: str | None = Field(default=None, max_length=160)
    provider_message_id: str | None = Field(default=None, max_length=160)
    last_error_code: str | None = Field(default=None, max_length=64)
    last_error_detail: str | None = None
    metadata: dict[str, Any] = Field(default_factory=dict)
    read_at: datetime | None = None
    sent_at: datetime | None = None
    next_retry_at: datetime | None = None
    created_at: datetime
    updated_at: datetime

    @field_validator("created_at", "updated_at")
    @classmethod
    def _validate_timestamps(cls, value: datetime) -> datetime:
        return _ensure_utc(value)

    @field_validator("read_at", "sent_at", "next_retry_at")
    @classmethod
    def _validate_opt_timestamps(cls, value: datetime | None) -> datetime | None:
        return _ensure_optional_utc(value)


class NotificationPreferenceRecord(BaseModel):
    """Per-user channel and language notification preferences."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    id: UUID = Field(default_factory=uuid4)
    channel: Channel
    user_ref: str = Field(min_length=1, max_length=128)
    preferred_language: Language = Language.EN
    in_app_enabled: bool = True
    telegram_enabled: bool = True
    whatsapp_enabled: bool = True
    email_enabled: bool = False
    sms_enabled: bool = False
    updated_at: datetime

    @field_validator("updated_at")
    @classmethod
    def _validate_updated(cls, value: datetime) -> datetime:
        return _ensure_utc(value)


class RealtimeEvent(BaseModel):
    """Role-scoped real-time dashboard event delivered over SSE or WebSockets."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    event_id: str
    sequence: int = Field(ge=1)
    event_type: str = Field(min_length=1, max_length=64)
    timestamp: datetime
    complaint_id: str | None = None
    department_code: str | None = None
    originating_channel: Channel | None = None
    incident_id: str | None = None
    target_roles: tuple[Role, ...] = ()
    target_actor_ids: tuple[str, ...] = ()
    payload: dict[str, Any] = Field(default_factory=dict)

    @field_validator("timestamp")
    @classmethod
    def _validate_ts(cls, value: datetime) -> datetime:
        return _ensure_utc(value)


class CitizenChallengeRecord(BaseModel):
    """Cryptographically hashed single-use channel verification challenge."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    challenge_id: UUID = Field(default_factory=uuid4)
    complaint_id: str
    originating_channel: Channel
    channel_user_ref: str = Field(min_length=1, max_length=128)
    code_hash: str = Field(min_length=32, max_length=128)
    attempt_count: int = Field(default=0, ge=0)
    max_attempts: int = Field(default=5, ge=1)
    expires_at: datetime
    consumed_at: datetime | None = None
    invalidated_at: datetime | None = None
    created_at: datetime

    @field_validator("complaint_id")
    @classmethod
    def _validate_cid(cls, value: str) -> str:
        cleaned = value.strip().upper()
        if not is_valid_complaint_id(cleaned):
            raise ValueError("complaint_id must follow canonical HF-YYYY-XXXXXXXX format.")
        return cleaned

    @field_validator("expires_at", "created_at")
    @classmethod
    def _validate_req_ts(cls, value: datetime) -> datetime:
        return _ensure_utc(value)

    @field_validator("consumed_at", "invalidated_at")
    @classmethod
    def _validate_opt_ts(cls, value: datetime | None) -> datetime | None:
        return _ensure_optional_utc(value)


class WorkerHeartbeatRecord(BaseModel):
    """Durable background worker heartbeat persisted for cross-process /ops/status."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    worker_name: str = Field(min_length=1, max_length=64)
    status: str = Field(min_length=1, max_length=32)
    last_heartbeat: datetime
    iterations: int = Field(ge=0)
    notifications_retried: int = Field(default=0, ge=0)
    recommendations_refreshed: int = Field(default=0, ge=0)
    updated_at: datetime

    @field_validator("last_heartbeat", "updated_at")
    @classmethod
    def _validate_hb_ts(cls, value: datetime) -> datetime:
        return _ensure_utc(value)
