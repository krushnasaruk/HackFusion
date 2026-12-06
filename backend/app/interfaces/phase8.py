"""Persistence protocols for Phase 8 communications, webhooks, notifications, and prefs."""

from __future__ import annotations

from collections.abc import Sequence
from datetime import datetime
from typing import Protocol
from uuid import UUID

from app.models.enums import Channel, NotificationChannel, NotificationDeliveryStatus
from app.models.phase8 import (
    CitizenChallengeRecord,
    ComplaintCommunicationRecord,
    NotificationPreferenceRecord,
    NotificationRecord,
    WebhookEventRecord,
    WorkerHeartbeatRecord,
)


class CommunicationRepository(Protocol):
    """Protocol abstracting complaint notes, clarification threads, and dispute logs."""

    async def add_entry(self, entry: ComplaintCommunicationRecord) -> ComplaintCommunicationRecord:
        """Persist a new complaint communication entry."""
        ...

    async def list_for_complaint(
        self,
        complaint_id: str,
        *,
        citizen_visible_only: bool = False,
        limit: int = 200,
        offset: int = 0,
    ) -> Sequence[ComplaintCommunicationRecord]:
        """List communications for a complaint enforcing visibility scoping."""
        ...


class WebhookEventRepository(Protocol):
    """Protocol abstracting idempotent webhook receipt & status deduplication."""

    async def try_claim_event(self, event: WebhookEventRecord) -> bool:
        """Persist event claim if unseen; return False if duplicate already exists."""
        ...

    async def update_status(
        self,
        *,
        channel: Channel,
        external_message_id: str,
        event_kind: str,
        status: str,
        processed_at: datetime,
        complaint_id: str | None = None,
        error_code: str | None = None,
    ) -> None:
        """Update webhook processing status and timestamp after handling."""
        ...

    async def count_failed(self) -> int:
        """Return total recorded failed webhook events."""
        ...


class NotificationRepository(Protocol):
    """Protocol abstracting durable unified notifications and user preferences."""

    async def create(self, record: NotificationRecord) -> NotificationRecord:
        """Persist a notification, returning existing record if idempotency key collides."""
        ...

    async def get_by_id(self, notification_id: UUID) -> NotificationRecord | None:
        """Fetch notification by primary UUID."""
        ...

    async def update_delivery(
        self,
        *,
        notification_id: UUID,
        status: NotificationDeliveryStatus,
        attempt_count: int,
        provider_message_id: str | None,
        last_error_code: str | None,
        last_error_detail: str | None,
        sent_at: datetime | None,
        updated_at: datetime,
        next_retry_at: datetime | None = None,
    ) -> NotificationRecord:
        """Update delivery attempt count, status, and error metadata."""
        ...

    async def update_status_by_provider_message_id(
        self,
        *,
        provider_message_id: str,
        status: NotificationDeliveryStatus,
        error_code: str | None,
        updated_at: datetime,
    ) -> NotificationRecord | None:
        """Update delivery state when provider webhook reports status change."""
        ...

    async def mark_read(
        self,
        *,
        notification_id: UUID,
        recipient_user_ref: str,
        read_at: datetime,
        originating_channel: Channel | None = None,
        scoped_complaint_id: str | None = None,
        additional_refs: Sequence[str] = (),
        department_code: str | None = None,
    ) -> NotificationRecord:
        """Mark a citizen/staff notification as read respecting ownership and channel scope."""
        ...

    async def list_for_recipient(
        self,
        *,
        recipient_user_ref: str,
        recipient_channel: NotificationChannel | None = None,
        unread_only: bool = False,
        originating_channel: Channel | None = None,
        scoped_complaint_id: str | None = None,
        additional_refs: Sequence[str] = (),
        department_code: str | None = None,
        limit: int = 50,
        offset: int = 0,
    ) -> Sequence[NotificationRecord]:
        """List notifications strictly belonging to recipient_user_ref within scope."""
        ...

    async def list_retryable(
        self, *, limit: int = 50, due_before: datetime | None = None
    ) -> Sequence[NotificationRecord]:
        """List failed/pending notifications eligible for retry sweeps."""
        ...

    async def count_failed(self) -> int:
        """Return count of failed notifications for operational health monitoring."""
        ...

    async def get_preferences(
        self,
        *,
        channel: Channel,
        user_ref: str,
    ) -> NotificationPreferenceRecord | None:
        """Fetch stored notification preferences for (channel, user_ref)."""
        ...

    async def upsert_preferences(
        self,
        record: NotificationPreferenceRecord,
    ) -> NotificationPreferenceRecord:
        """Create or update user channel notification preferences."""
        ...


class CitizenChallengeRepository(Protocol):
    """Protocol abstracting single-use citizen identity verification challenges."""

    async def create(self, challenge: CitizenChallengeRecord) -> CitizenChallengeRecord:
        """Persist a hashed citizen verification challenge."""
        ...

    async def invalidate_active_for_subject(
        self,
        *,
        complaint_id: str,
        originating_channel: Channel,
        channel_user_ref: str,
        invalidated_at: datetime,
    ) -> None:
        """Invalidate any previously unconsumed active challenges for the same subject."""
        ...

    async def get_by_id(self, challenge_id: UUID) -> CitizenChallengeRecord | None:
        """Retrieve challenge record by UUID."""
        ...

    async def increment_failed_attempt(
        self,
        *,
        challenge_id: UUID,
        max_attempts: int,
        attempted_at: datetime,
    ) -> CitizenChallengeRecord:
        """Atomically increment attempt count and invalidate if attempt limit reached."""
        ...

    async def mark_consumed(
        self,
        *,
        challenge_id: UUID,
        consumed_at: datetime,
    ) -> CitizenChallengeRecord | None:
        """Atomically mark an unconsumed, active challenge as consumed; return None on replay."""
        ...


class WorkerHeartbeatRepository(Protocol):
    """Protocol abstracting durable cross-process worker heartbeat status."""

    async def upsert_heartbeat(self, record: WorkerHeartbeatRecord) -> WorkerHeartbeatRecord:
        """Insert or update worker heartbeat telemetry."""
        ...

    async def get_latest(self, worker_name: str = "default") -> WorkerHeartbeatRecord | None:
        """Fetch latest persisted heartbeat for worker_name."""
        ...
