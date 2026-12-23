"""Explicit conversation state machine and temporary in-memory session store.

NOTE: InMemoryConversationStore is temporary for Phase 2 development and
testing. Durable external session storage (e.g. Redis or PostgreSQL) is
required before production deployment.
"""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import datetime
from enum import StrEnum
from typing import Literal, Protocol

from pydantic import BaseModel, ConfigDict

from app.core.errors import ValidationAppError
from app.models.enums import Language, UrgencyLevel


class ConversationState(StrEnum):
    """Explicit states for the guided Telegram complaint intake workflow."""

    IDLE = "idle"
    LANGUAGE_SELECTION = "language_selection"
    DESCRIPTION = "description"
    CLARIFICATION = "clarification"
    CATEGORY = "category"
    LOCATION = "location"
    URGENCY = "urgency"
    CONFIRMATION = "confirmation"
    COMPLETED = "completed"
    CANCELLED = "cancelled"


ACTIVE_DRAFT_STATES: frozenset[ConversationState] = frozenset(
    {
        ConversationState.LANGUAGE_SELECTION,
        ConversationState.DESCRIPTION,
        ConversationState.CLARIFICATION,
        ConversationState.CATEGORY,
        ConversationState.LOCATION,
        ConversationState.URGENCY,
        ConversationState.CONFIRMATION,
    }
)

ALLOWED_TRANSITIONS: dict[ConversationState, frozenset[ConversationState]] = {
    ConversationState.IDLE: frozenset(
        {
            ConversationState.LANGUAGE_SELECTION,
            ConversationState.DESCRIPTION,
            ConversationState.CLARIFICATION,
            ConversationState.CATEGORY,
            ConversationState.CONFIRMATION,
        }
    ),
    ConversationState.LANGUAGE_SELECTION: frozenset(
        {
            ConversationState.DESCRIPTION,
            ConversationState.CONFIRMATION,
            ConversationState.CANCELLED,
        }
    ),
    ConversationState.DESCRIPTION: frozenset(
        {
            ConversationState.CATEGORY,
            ConversationState.CLARIFICATION,
            ConversationState.LOCATION,
            ConversationState.CONFIRMATION,
            ConversationState.CANCELLED,
        }
    ),
    ConversationState.CLARIFICATION: frozenset(
        {
            ConversationState.CLARIFICATION,
            ConversationState.CATEGORY,
            ConversationState.LOCATION,
            ConversationState.CONFIRMATION,
            ConversationState.CANCELLED,
        }
    ),
    ConversationState.CATEGORY: frozenset(
        {
            ConversationState.LOCATION,
            ConversationState.CONFIRMATION,
            ConversationState.CANCELLED,
        }
    ),
    ConversationState.LOCATION: frozenset(
        {
            ConversationState.URGENCY,
            ConversationState.CONFIRMATION,
            ConversationState.CANCELLED,
        }
    ),
    ConversationState.URGENCY: frozenset(
        {
            ConversationState.CONFIRMATION,
            ConversationState.CANCELLED,
        }
    ),
    ConversationState.CONFIRMATION: frozenset(
        {
            ConversationState.COMPLETED,
            ConversationState.CANCELLED,
            ConversationState.LANGUAGE_SELECTION,
            ConversationState.DESCRIPTION,
            ConversationState.CATEGORY,
            ConversationState.LOCATION,
            ConversationState.URGENCY,
        }
    ),
    ConversationState.COMPLETED: frozenset(
        {
            ConversationState.LANGUAGE_SELECTION,
            ConversationState.DESCRIPTION,
            ConversationState.CLARIFICATION,
            ConversationState.CATEGORY,
            ConversationState.CONFIRMATION,
        }
    ),
    ConversationState.CANCELLED: frozenset(
        {
            ConversationState.LANGUAGE_SELECTION,
            ConversationState.DESCRIPTION,
            ConversationState.CLARIFICATION,
            ConversationState.CATEGORY,
            ConversationState.CONFIRMATION,
        }
    ),
}


def can_transition(current: ConversationState, target: ConversationState) -> bool:
    """Return True if transitioning from current to target is permitted."""
    return target in ALLOWED_TRANSITIONS.get(current, frozenset())


def assert_valid_transition(current: ConversationState, target: ConversationState) -> None:
    """Raise ValidationAppError if state transition is invalid."""
    if not can_transition(current, target):
        raise ValidationAppError(
            f"Invalid conversation transition from '{current.value}' to '{target.value}'.",
            code="invalid_conversation_transition",
        )


class ConversationSession(BaseModel):
    """Minimal per-user conversation state without unnecessary personal profile data."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    user_key: str
    state: ConversationState = ConversationState.IDLE
    intake_mode: Literal["manual", "ai"] = "manual"
    language: Language | None = None
    description: str | None = None
    original_message: str | None = None
    ai_summary: str | None = None
    ai_decision_id: str | None = None
    ai_requires_human_review: bool | None = None
    ai_identity_hiding: bool | None = None
    missing_fields: tuple[str, ...] = ()
    pending_clarification_field: str | None = None
    clarification_count: int = 0
    reported_duration: str | None = None
    category_code: str | None = None
    subcategory_code: str | None = None
    category_label: str | None = None
    classification_confidence: float | None = None
    location: str | None = None
    urgency: UrgencyLevel | None = None
    submission_idempotency_key: str | None = None
    completed_complaint_id: str | None = None
    return_to_confirmation: bool = False
    created_at: datetime
    updated_at: datetime

    def is_expired(self, now: datetime, ttl_seconds: int) -> bool:
        """Return True if an active draft has exceeded the configured inactivity TTL."""
        if self.state not in ACTIVE_DRAFT_STATES:
            return False
        return (now - self.updated_at).total_seconds() > ttl_seconds

    def is_ready_for_confirmation(self) -> bool:
        """Return True only when all required complaint fields are populated."""
        return all(
            (
                self.language is not None,
                self.description is not None,
                self.category_code is not None,
                self.category_label is not None,
                self.location is not None,
                self.urgency is not None,
            )
        )

    def clear_draft(
        self,
        *,
        now: datetime,
        next_state: ConversationState,
        completed_complaint_id: str | None = None,
    ) -> ConversationSession:
        """Drop sensitive draft fields when cancelling, expiring, or completing."""
        return ConversationSession(
            user_key=self.user_key,
            state=next_state,
            intake_mode="manual",
            language=self.language,
            description=None,
            original_message=None,
            ai_summary=None,
            ai_decision_id=None,
            ai_requires_human_review=None,
            ai_identity_hiding=None,
            missing_fields=(),
            pending_clarification_field=None,
            clarification_count=0,
            reported_duration=None,
            category_code=None,
            subcategory_code=None,
            category_label=None,
            classification_confidence=None,
            location=None,
            urgency=None,
            submission_idempotency_key=None,
            completed_complaint_id=completed_complaint_id,
            return_to_confirmation=False,
            created_at=self.created_at,
            updated_at=now,
        )


class ConversationStore(Protocol):
    """Protocol abstracting Telegram conversation persistence."""

    async def get(self, user_key: str) -> ConversationSession | None:
        """Fetch existing conversation session for a user key, or None."""
        ...

    async def save(self, session: ConversationSession) -> None:
        """Persist updated conversation session."""
        ...

    async def delete(self, user_key: str) -> None:
        """Remove a conversation session."""
        ...

    @asynccontextmanager
    def user_lock(self, user_key: str) -> AsyncIterator[None]:
        """Serialize concurrent updates from the same platform user."""
        ...


class InMemoryConversationStore:
    """Temporary Phase 2 in-memory ConversationStore (not durable across restarts)."""

    def __init__(self) -> None:
        self._sessions: dict[str, ConversationSession] = {}
        self._user_locks: dict[str, asyncio.Lock] = {}
        self._store_lock = asyncio.Lock()

    async def get(self, user_key: str) -> ConversationSession | None:
        """Return stored session for user_key, or None."""
        async with self._store_lock:
            return self._sessions.get(user_key)

    async def save(self, session: ConversationSession) -> None:
        """Save conversation session in memory."""
        async with self._store_lock:
            self._sessions[session.user_key] = session

    async def delete(self, user_key: str) -> None:
        """Delete stored session if present."""
        async with self._store_lock:
            self._sessions.pop(user_key, None)

    @asynccontextmanager
    async def user_lock(self, user_key: str) -> AsyncIterator[None]:
        """Acquire a per-user async lock to prevent duplicate double-tap races."""
        async with self._store_lock:
            lock = self._user_locks.setdefault(user_key, asyncio.Lock())
        async with lock:
            yield
