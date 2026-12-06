"""Channel-neutral message metadata contracts shared by Telegram, WhatsApp, and future channels."""

from __future__ import annotations

from datetime import UTC, datetime
from enum import StrEnum

from pydantic import BaseModel, ConfigDict, Field, field_validator

from app.models.enums import Channel


class NormalizedMessageKind(StrEnum):
    """Channel-independent incoming event classification."""

    COMMAND = "command"
    TEXT = "text"
    INTERACTIVE = "interactive"
    UNSUPPORTED = "unsupported"


class NormalizedChannelMessage(BaseModel):
    """Canonical inbound channel payload preserving required traceability attributes."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    channel: Channel
    channel_user_ref: str = Field(min_length=1, max_length=128)
    external_message_id: str = Field(min_length=1, max_length=160)
    conversation_reference: str = Field(min_length=1, max_length=160)
    event_kind: NormalizedMessageKind
    original_message: str | None = None
    command: str | None = None
    command_args: str = ""
    interactive_id: str | None = None
    unsupported_media_type: str | None = None
    submission_timestamp: datetime

    @field_validator("submission_timestamp")
    @classmethod
    def _validate_ts(cls, value: datetime) -> datetime:
        if value.tzinfo is None or value.utcoffset() is None:
            raise ValueError("submission_timestamp must be timezone-aware.")
        return value.astimezone(UTC)
