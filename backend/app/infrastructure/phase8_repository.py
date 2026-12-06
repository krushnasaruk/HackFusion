"""In-memory Phase 8 repositories for isolated unit and fast integration tests."""

from __future__ import annotations

import asyncio
from collections.abc import Sequence
from datetime import UTC, datetime, timedelta
from uuid import UUID

from app.core.errors import AuthorizationError, NotFoundError
from app.models.enums import (
    Channel,
    CommunicationVisibility,
    NotificationChannel,
    NotificationDeliveryStatus,
    WebhookProcessingStatus,
)
from app.models.phase8 import (
    CitizenChallengeRecord,
    ComplaintCommunicationRecord,
    NotificationPreferenceRecord,
    NotificationRecord,
    WebhookEventRecord,
    WorkerHeartbeatRecord,
)


class InMemoryCommunicationRepository:
    """In-memory store for complaint notes, clarifications, and resolution disputes."""

    def __init__(self) -> None:
        self._entries: list[ComplaintCommunicationRecord] = []
        self._lock = asyncio.Lock()

    async def add_entry(self, entry: ComplaintCommunicationRecord) -> ComplaintCommunicationRecord:
        """Append communication entry safely under lock."""
        async with self._lock:
            self._entries.append(entry)
            return entry

    async def list_for_complaint(
        self,
        complaint_id: str,
        *,
        citizen_visible_only: bool = False,
        limit: int = 200,
        offset: int = 0,
    ) -> tuple[ComplaintCommunicationRecord, ...]:
        """Return communications scoped to complaint_id and visibility."""
        cleaned_id = complaint_id.strip().upper()
        async with self._lock:
            matches = [
                item
                for item in self._entries
                if item.complaint_id == cleaned_id
                and (
                    not citizen_visible_only
                    or item.visibility == CommunicationVisibility.CITIZEN_VISIBLE
                )
            ]
        matches.sort(key=lambda item: item.created_at)
        return tuple(matches[offset : offset + limit])


class InMemoryWebhookEventRepository:
    """In-memory idempotency store for incoming channel webhooks."""

    def __init__(self) -> None:
        self._events: dict[tuple[Channel, str, str], WebhookEventRecord] = {}
        self._lock = asyncio.Lock()

    async def try_claim_event(self, event: WebhookEventRecord) -> bool:
        """Atomically record claim, reclaiming previously failed deliveries for safe retry."""
        key = (event.channel, event.external_message_id, event.event_kind)
        async with self._lock:
            existing = self._events.get(key)
            if (
                existing is not None
                and existing.processing_status != WebhookProcessingStatus.FAILED
            ):
                return False
            self._events[key] = event
            return True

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
        """Update webhook processing status."""
        key = (channel, external_message_id, event_kind)
        async with self._lock:
            existing = self._events.get(key)
            if existing is not None:
                self._events[key] = existing.model_copy(
                    update={
                        "processing_status": WebhookProcessingStatus(status),
                        "processed_at": processed_at.astimezone(UTC),
                        "complaint_id": complaint_id or existing.complaint_id,
                        "error_code": error_code,
                    }
                )

    async def count_failed(self) -> int:
        """Return count of webhook events recorded with failed status."""
        async with self._lock:
            return sum(
                1
                for item in self._events.values()
                if item.processing_status == WebhookProcessingStatus.FAILED
            )


class InMemoryNotificationRepository:
    """In-memory NotificationRepository and preferences store for isolated testing."""

    def __init__(self) -> None:
        self._by_id: dict[UUID, NotificationRecord] = {}
        self._idempotency: dict[tuple[NotificationChannel, str, str], UUID] = {}
        self._prefs: dict[tuple[Channel, str], NotificationPreferenceRecord] = {}
        self._lock = asyncio.Lock()

    async def create(self, record: NotificationRecord) -> NotificationRecord:
        """Persist notification with idempotency dedupe."""
        async with self._lock:
            if record.idempotency_key is not None:
                key = (record.recipient_channel, record.recipient_user_ref, record.idempotency_key)
                existing_id = self._idempotency.get(key)
                if existing_id is not None and existing_id in self._by_id:
                    return self._by_id[existing_id]
                self._idempotency[key] = record.notification_id
            self._by_id[record.notification_id] = record
            return record

    async def get_by_id(self, notification_id: UUID) -> NotificationRecord | None:
        """Return notification by UUID or None."""
        async with self._lock:
            return self._by_id.get(notification_id)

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
        """Update delivery telemetry fields."""
        async with self._lock:
            existing = self._by_id.get(notification_id)
            if existing is None:
                raise NotFoundError(f"Notification '{notification_id}' was not found.")
            updated = existing.model_copy(
                update={
                    "delivery_status": status,
                    "attempt_count": attempt_count,
                    "provider_message_id": provider_message_id or existing.provider_message_id,
                    "last_error_code": last_error_code,
                    "last_error_detail": last_error_detail,
                    "sent_at": sent_at.astimezone(UTC) if sent_at is not None else existing.sent_at,
                    "next_retry_at": next_retry_at.astimezone(UTC)
                    if next_retry_at is not None
                    else None,
                    "updated_at": updated_at.astimezone(UTC),
                }
            )
            self._by_id[notification_id] = updated
            return updated

    async def update_status_by_provider_message_id(
        self,
        *,
        provider_message_id: str,
        status: NotificationDeliveryStatus,
        error_code: str | None,
        updated_at: datetime,
    ) -> NotificationRecord | None:
        """Update delivery status matching provider_message_id, if present."""
        async with self._lock:
            for nid, rec in list(self._by_id.items()):
                if rec.provider_message_id == provider_message_id:
                    updated = rec.model_copy(
                        update={
                            "delivery_status": status,
                            "last_error_code": error_code,
                            "updated_at": updated_at.astimezone(UTC),
                        }
                    )
                    self._by_id[nid] = updated
                    return updated
        return None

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
        """Mark notification read only if owned by caller and matching channel/complaint scope."""
        allowed_refs = {recipient_user_ref, *additional_refs}
        async with self._lock:
            existing = self._by_id.get(notification_id)
            if existing is None:
                raise NotFoundError(f"Notification '{notification_id}' was not found.")
            if existing.recipient_user_ref not in allowed_refs:
                raise AuthorizationError("You do not have permission to update this notification.")
            if originating_channel is not None:
                meta_ch = str(existing.metadata.get("originating_channel") or "").strip().lower()
                if not meta_ch or meta_ch != originating_channel.value:
                    raise AuthorizationError("Notification belongs to a different channel.")
            if scoped_complaint_id is not None and existing.complaint_id != scoped_complaint_id:
                raise AuthorizationError("Notification is outside scoped grievance authorization.")
            if department_code is not None and existing.recipient_user_ref in {
                "officer-queue",
                "supervisor-queue",
            }:
                meta_dept = str(existing.metadata.get("department_code") or "").strip().lower()
                if not meta_dept or meta_dept != department_code.strip().lower():
                    raise AuthorizationError(
                        "Notification queue item is outside caller department."
                    )
            ts = read_at.astimezone(UTC)
            updated = existing.model_copy(
                update={
                    "delivery_status": NotificationDeliveryStatus.READ,
                    "read_at": ts,
                    "updated_at": ts,
                }
            )
            self._by_id[notification_id] = updated
            return updated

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
    ) -> tuple[NotificationRecord, ...]:
        """List notifications owned strictly by recipient_user_ref within authorized scope."""
        allowed_refs = {recipient_user_ref, *additional_refs}
        dept_norm = department_code.strip().lower() if department_code else None
        async with self._lock:
            items: list[NotificationRecord] = []
            for rec in self._by_id.values():
                if rec.recipient_user_ref not in allowed_refs:
                    continue
                if recipient_channel is not None and rec.recipient_channel != recipient_channel:
                    continue
                if unread_only and rec.read_at is not None:
                    continue
                if originating_channel is not None:
                    meta_ch = str(rec.metadata.get("originating_channel") or "").strip().lower()
                    if not meta_ch or meta_ch != originating_channel.value:
                        continue
                if scoped_complaint_id is not None and rec.complaint_id != scoped_complaint_id:
                    continue
                if dept_norm is not None and rec.recipient_user_ref in {
                    "officer-queue",
                    "supervisor-queue",
                }:
                    meta_dept = str(rec.metadata.get("department_code") or "").strip().lower()
                    if not meta_dept or meta_dept != dept_norm:
                        continue
                items.append(rec)
        items.sort(key=lambda item: item.created_at, reverse=True)
        return tuple(items[offset : offset + limit])

    async def list_retryable(
        self, *, limit: int = 50, due_before: datetime | None = None
    ) -> tuple[NotificationRecord, ...]:
        """Return retryable records and claim a short lease when due_before is set."""
        due_utc = due_before.astimezone(UTC) if due_before is not None else None
        async with self._lock:
            items = [
                rec
                for rec in self._by_id.values()
                if rec.delivery_status
                in {NotificationDeliveryStatus.FAILED, NotificationDeliveryStatus.PENDING}
                and rec.attempt_count < rec.max_attempts
                and (due_utc is None or rec.next_retry_at is None or rec.next_retry_at <= due_utc)
            ]
            items.sort(key=lambda item: item.created_at)
            claimed = items[:limit]
            if due_utc is not None:
                lease_until = due_utc + timedelta(seconds=30)
                claimed_out: list[NotificationRecord] = []
                for rec in claimed:
                    leased = rec.model_copy(update={"next_retry_at": lease_until})
                    self._by_id[rec.notification_id] = leased
                    claimed_out.append(leased)
                return tuple(claimed_out)
            return tuple(claimed)

    async def count_failed(self) -> int:
        """Return failed notification count."""
        async with self._lock:
            return sum(
                1
                for item in self._by_id.values()
                if item.delivery_status == NotificationDeliveryStatus.FAILED
            )

    async def get_preferences(
        self,
        *,
        channel: Channel,
        user_ref: str,
    ) -> NotificationPreferenceRecord | None:
        """Fetch notification preferences."""
        async with self._lock:
            return self._prefs.get((channel, user_ref))

    async def upsert_preferences(
        self,
        record: NotificationPreferenceRecord,
    ) -> NotificationPreferenceRecord:
        """Upsert notification preferences."""
        async with self._lock:
            self._prefs[(record.channel, record.user_ref)] = record
            return record


class InMemoryCitizenChallengeRepository:
    """In-memory single-use citizen verification challenge store."""

    def __init__(self) -> None:
        self._by_id: dict[UUID, CitizenChallengeRecord] = {}
        self._lock = asyncio.Lock()

    async def create(self, challenge: CitizenChallengeRecord) -> CitizenChallengeRecord:
        """Store challenge record cleanly under lock."""
        async with self._lock:
            self._by_id[challenge.challenge_id] = challenge
            return challenge

    async def invalidate_active_for_subject(
        self,
        *,
        complaint_id: str,
        originating_channel: Channel,
        channel_user_ref: str,
        invalidated_at: datetime,
    ) -> None:
        """Invalidate prior unconsumed challenges for the same citizen & complaint."""
        ts = invalidated_at.astimezone(UTC)
        cleaned_id = complaint_id.strip().upper()
        async with self._lock:
            for cid, rec in list(self._by_id.items()):
                if (
                    rec.complaint_id == cleaned_id
                    and rec.originating_channel == originating_channel
                    and rec.channel_user_ref == channel_user_ref
                    and rec.consumed_at is None
                    and rec.invalidated_at is None
                ):
                    self._by_id[cid] = rec.model_copy(update={"invalidated_at": ts})

    async def get_by_id(self, challenge_id: UUID) -> CitizenChallengeRecord | None:
        """Fetch challenge record by UUID."""
        async with self._lock:
            return self._by_id.get(challenge_id)

    async def increment_failed_attempt(
        self,
        *,
        challenge_id: UUID,
        max_attempts: int,
        attempted_at: datetime,
    ) -> CitizenChallengeRecord:
        """Increment attempt count and lock out once max_attempts is reached."""
        ts = attempted_at.astimezone(UTC)
        async with self._lock:
            existing = self._by_id.get(challenge_id)
            if existing is None:
                raise NotFoundError(f"Challenge '{challenge_id}' was not found.")
            new_attempts = existing.attempt_count + 1
            invalidated = ts if new_attempts >= max_attempts else existing.invalidated_at
            updated = existing.model_copy(
                update={"attempt_count": new_attempts, "invalidated_at": invalidated}
            )
            self._by_id[challenge_id] = updated
            return updated

    async def mark_consumed(
        self,
        *,
        challenge_id: UUID,
        consumed_at: datetime,
    ) -> CitizenChallengeRecord | None:
        """Consume challenge atomically; return None if already consumed or invalidated."""
        ts = consumed_at.astimezone(UTC)
        async with self._lock:
            existing = self._by_id.get(challenge_id)
            if existing is None:
                return None
            if (
                existing.consumed_at is not None
                or existing.invalidated_at is not None
                or existing.expires_at < ts
            ):
                return None
            updated = existing.model_copy(update={"consumed_at": ts})
            self._by_id[challenge_id] = updated
            return updated


class InMemoryWorkerHeartbeatRepository:
    """In-memory worker heartbeat store for unit/integration tests."""

    def __init__(self) -> None:
        self._heartbeats: dict[str, WorkerHeartbeatRecord] = {}
        self._lock = asyncio.Lock()

    async def upsert_heartbeat(self, record: WorkerHeartbeatRecord) -> WorkerHeartbeatRecord:
        """Persist latest worker heartbeat."""
        async with self._lock:
            self._heartbeats[record.worker_name] = record
            return record

    async def get_latest(self, worker_name: str = "default") -> WorkerHeartbeatRecord | None:
        """Fetch latest stored heartbeat for worker_name."""
        async with self._lock:
            return self._heartbeats.get(worker_name)
