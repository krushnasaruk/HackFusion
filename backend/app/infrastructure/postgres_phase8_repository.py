"""PostgreSQL repositories for Phase 8 communications, webhooks, notifications, and prefs."""

from __future__ import annotations

import logging
from collections.abc import Sequence
from datetime import UTC, datetime, timedelta
from uuid import UUID

from sqlalchemy import ColumnElement, and_, desc, func, not_, or_, select, update
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.engine import RowMapping
from sqlalchemy.exc import IntegrityError, SQLAlchemyError

from app.core.errors import AuthorizationError, NotFoundError, ServiceUnavailableError
from app.core.logging import APP_LOGGER_NAME
from app.database.engine import DatabaseManager
from app.database.tables import (
    citizen_verification_challenges_table,
    complaint_communications_table,
    notification_preferences_table,
    notifications_table,
    webhook_events_table,
    worker_heartbeats_table,
)
from app.models.enums import (
    ActorType,
    Channel,
    CommunicationEntryType,
    CommunicationVisibility,
    Language,
    NotificationChannel,
    NotificationDeliveryStatus,
    NotificationEventType,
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

_logger = logging.getLogger(f"{APP_LOGGER_NAME}.phase8_repo")


def _to_utc(dt: datetime) -> datetime:
    if dt.tzinfo is None:
        return dt.replace(tzinfo=UTC)
    return dt.astimezone(UTC)


def _row_to_communication(row: RowMapping) -> ComplaintCommunicationRecord:
    raw_meta = row["metadata"] if isinstance(row["metadata"], dict) else {}
    return ComplaintCommunicationRecord(
        id=row["id"] if isinstance(row["id"], UUID) else UUID(str(row["id"])),
        complaint_id=str(row["complaint_id"]),
        entry_type=CommunicationEntryType(str(row["entry_type"])),
        visibility=CommunicationVisibility(str(row["visibility"])),
        author_actor_type=ActorType(str(row["author_actor_type"])),
        author_actor_id=str(row["author_actor_id"]),
        body=str(row["body"]),
        metadata=dict(raw_meta),
        created_at=_to_utc(row["created_at"]),
    )


def _row_to_notification(row: RowMapping) -> NotificationRecord:
    raw_meta = row["metadata"] if isinstance(row["metadata"], dict) else {}
    return NotificationRecord(
        notification_id=(
            row["notification_id"]
            if isinstance(row["notification_id"], UUID)
            else UUID(str(row["notification_id"]))
        ),
        complaint_id=str(row["complaint_id"]) if row["complaint_id"] is not None else None,
        recipient_channel=NotificationChannel(str(row["recipient_channel"])),
        recipient_user_ref=str(row["recipient_user_ref"]),
        event_type=NotificationEventType(str(row["event_type"])),
        template_key=str(row["template_key"]),
        language=Language(str(row["language"])),
        subject=str(row["subject"]),
        body=str(row["body"]),
        is_sensitive_redacted=bool(row["is_sensitive_redacted"]),
        delivery_status=NotificationDeliveryStatus(str(row["delivery_status"])),
        attempt_count=int(row["attempt_count"]),
        max_attempts=int(row["max_attempts"]),
        idempotency_key=(
            str(row["idempotency_key"]) if row["idempotency_key"] is not None else None
        ),
        provider_message_id=(
            str(row["provider_message_id"]) if row["provider_message_id"] is not None else None
        ),
        last_error_code=(
            str(row["last_error_code"]) if row["last_error_code"] is not None else None
        ),
        last_error_detail=(
            str(row["last_error_detail"]) if row["last_error_detail"] is not None else None
        ),
        metadata=dict(raw_meta),
        read_at=_to_utc(row["read_at"]) if row["read_at"] is not None else None,
        sent_at=_to_utc(row["sent_at"]) if row["sent_at"] is not None else None,
        next_retry_at=(
            _to_utc(row["next_retry_at"]) if row.get("next_retry_at") is not None else None
        ),
        created_at=_to_utc(row["created_at"]),
        updated_at=_to_utc(row["updated_at"]),
    )


def _row_to_preferences(row: RowMapping) -> NotificationPreferenceRecord:
    return NotificationPreferenceRecord(
        id=row["id"] if isinstance(row["id"], UUID) else UUID(str(row["id"])),
        channel=Channel(str(row["channel"])),
        user_ref=str(row["user_ref"]),
        preferred_language=Language(str(row["preferred_language"])),
        in_app_enabled=bool(row["in_app_enabled"]),
        telegram_enabled=bool(row["telegram_enabled"]),
        whatsapp_enabled=bool(row["whatsapp_enabled"]),
        email_enabled=bool(row["email_enabled"]),
        sms_enabled=bool(row["sms_enabled"]),
        updated_at=_to_utc(row["updated_at"]),
    )


class PostgreSQLCommunicationRepository:
    """Durable PostgreSQL CommunicationRepository enforcing visibility separation."""

    def __init__(self, db_manager: DatabaseManager) -> None:
        self._db = db_manager

    async def add_entry(self, entry: ComplaintCommunicationRecord) -> ComplaintCommunicationRecord:
        """Insert a complaint communication entry."""
        stmt = (
            complaint_communications_table.insert()
            .values(
                id=entry.id,
                complaint_id=entry.complaint_id,
                entry_type=entry.entry_type.value,
                visibility=entry.visibility.value,
                author_actor_type=entry.author_actor_type.value,
                author_actor_id=entry.author_actor_id,
                body=entry.body,
                metadata=entry.metadata,
                created_at=entry.created_at,
            )
            .returning(*complaint_communications_table.c)
        )
        try:
            async with self._db.session_scope() as (session, _):
                row = (await session.execute(stmt)).mappings().one()
                return _row_to_communication(row)
        except ServiceUnavailableError:
            raise
        except (SQLAlchemyError, OSError, TimeoutError) as exc:
            _logger.error(
                "Failed to persist complaint communication",
                extra={"context": {"error_type": type(exc).__name__}},
            )
            raise ServiceUnavailableError(
                "Database service is temporarily unavailable.",
                code="database_unavailable",
            ) from exc

    async def list_for_complaint(
        self,
        complaint_id: str,
        *,
        citizen_visible_only: bool = False,
        limit: int = 200,
        offset: int = 0,
    ) -> tuple[ComplaintCommunicationRecord, ...]:
        """Fetch communications ordered chronologically."""
        cleaned = complaint_id.strip().upper()
        conditions = [complaint_communications_table.c.complaint_id == cleaned]
        if citizen_visible_only:
            conditions.append(
                complaint_communications_table.c.visibility
                == CommunicationVisibility.CITIZEN_VISIBLE.value
            )
        stmt = (
            select(complaint_communications_table)
            .where(and_(*conditions))
            .order_by(complaint_communications_table.c.created_at.asc())
            .limit(limit)
            .offset(offset)
        )
        try:
            async with self._db.session_scope() as (session, _):
                rows = (await session.execute(stmt)).mappings().all()
                return tuple(_row_to_communication(r) for r in rows)
        except ServiceUnavailableError:
            raise
        except (SQLAlchemyError, OSError, TimeoutError) as exc:
            _logger.error(
                "Failed to query complaint communications",
                extra={"context": {"error_type": type(exc).__name__}},
            )
            raise ServiceUnavailableError(
                "Database service is temporarily unavailable.",
                code="database_unavailable",
            ) from exc


class PostgreSQLWebhookEventRepository:
    """Durable PostgreSQL webhook deduplication and audit table repository."""

    def __init__(self, db_manager: DatabaseManager) -> None:
        self._db = db_manager

    async def try_claim_event(self, event: WebhookEventRecord) -> bool:
        """Atomically insert webhook claim, allowing reclaim only of previously FAILED events."""
        insert_stmt = pg_insert(webhook_events_table).values(
            id=event.id,
            channel=event.channel.value,
            external_message_id=event.external_message_id,
            event_kind=event.event_kind,
            channel_user_key_masked=event.channel_user_key_masked,
            payload_hash=event.payload_hash,
            processing_status=event.processing_status.value,
            complaint_id=event.complaint_id,
            error_code=event.error_code,
            received_at=event.received_at,
            processed_at=event.processed_at,
        )
        stmt = insert_stmt.on_conflict_do_update(
            constraint="uq_webhook_events_dedupe",
            set_={
                "payload_hash": insert_stmt.excluded.payload_hash,
                "processing_status": insert_stmt.excluded.processing_status,
                "channel_user_key_masked": insert_stmt.excluded.channel_user_key_masked,
                "error_code": None,
                "processed_at": None,
                "received_at": insert_stmt.excluded.received_at,
            },
            where=(
                webhook_events_table.c.processing_status == WebhookProcessingStatus.FAILED.value
            ),
        ).returning(webhook_events_table.c.id)
        try:
            async with self._db.session_scope() as (session, _):
                claimed_id = (await session.execute(stmt)).scalar_one_or_none()
                return claimed_id is not None
        except ServiceUnavailableError:
            raise
        except (SQLAlchemyError, OSError, TimeoutError) as exc:
            _logger.error(
                "Failed webhook idempotency claim",
                extra={"context": {"error_type": type(exc).__name__}},
            )
            raise ServiceUnavailableError(
                "Database service is temporarily unavailable.",
                code="database_unavailable",
            ) from exc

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
        """Update webhook processing status in PostgreSQL."""
        values: dict[str, object] = {
            "processing_status": status,
            "processed_at": _to_utc(processed_at),
            "error_code": error_code,
        }
        if complaint_id is not None:
            values["complaint_id"] = complaint_id
        stmt = (
            update(webhook_events_table)
            .where(
                and_(
                    webhook_events_table.c.channel == channel.value,
                    webhook_events_table.c.external_message_id == external_message_id,
                    webhook_events_table.c.event_kind == event_kind,
                )
            )
            .values(**values)
        )
        try:
            async with self._db.session_scope() as (session, _):
                await session.execute(stmt)
        except ServiceUnavailableError:
            raise
        except (SQLAlchemyError, OSError, TimeoutError) as exc:
            _logger.error(
                "Failed webhook status update",
                extra={"context": {"error_type": type(exc).__name__}},
            )
            raise ServiceUnavailableError(
                "Database service is temporarily unavailable.",
                code="database_unavailable",
            ) from exc

    async def count_failed(self) -> int:
        """Return count of failed webhooks."""
        stmt = (
            select(func.count())
            .select_from(webhook_events_table)
            .where(webhook_events_table.c.processing_status == "failed")
        )
        try:
            async with self._db.session_scope() as (session, _):
                val = (await session.execute(stmt)).scalar_one()
                return int(val or 0)
        except ServiceUnavailableError:
            raise
        except (SQLAlchemyError, OSError, TimeoutError) as exc:
            _logger.error(
                "Failed webhook failure count query",
                extra={"context": {"error_type": type(exc).__name__}},
            )
            raise ServiceUnavailableError(
                "Database service is temporarily unavailable.",
                code="database_unavailable",
            ) from exc


class PostgreSQLNotificationRepository:
    """Durable PostgreSQL repository for notifications and user preferences."""

    def __init__(self, db_manager: DatabaseManager) -> None:
        self._db = db_manager

    async def create(self, record: NotificationRecord) -> NotificationRecord:
        """Persist notification with idempotency dedupe."""
        try:
            async with self._db.session_scope() as (session, _):
                if record.idempotency_key is not None:
                    existing_stmt = select(notifications_table).where(
                        and_(
                            notifications_table.c.recipient_channel
                            == record.recipient_channel.value,
                            notifications_table.c.recipient_user_ref == record.recipient_user_ref,
                            notifications_table.c.idempotency_key == record.idempotency_key,
                        )
                    )
                    existing = (await session.execute(existing_stmt)).mappings().one_or_none()
                    if existing is not None:
                        return _row_to_notification(existing)

                insert_stmt = (
                    notifications_table.insert()
                    .values(
                        notification_id=record.notification_id,
                        complaint_id=record.complaint_id,
                        recipient_channel=record.recipient_channel.value,
                        recipient_user_ref=record.recipient_user_ref,
                        event_type=record.event_type.value,
                        template_key=record.template_key,
                        language=record.language.value,
                        subject=record.subject,
                        body=record.body,
                        is_sensitive_redacted=record.is_sensitive_redacted,
                        delivery_status=record.delivery_status.value,
                        attempt_count=record.attempt_count,
                        max_attempts=record.max_attempts,
                        idempotency_key=record.idempotency_key,
                        provider_message_id=record.provider_message_id,
                        last_error_code=record.last_error_code,
                        last_error_detail=record.last_error_detail,
                        metadata=record.metadata,
                        read_at=record.read_at,
                        sent_at=record.sent_at,
                        next_retry_at=record.next_retry_at,
                        created_at=record.created_at,
                        updated_at=record.updated_at,
                    )
                    .returning(*notifications_table.c)
                )
                try:
                    async with session.begin_nested():
                        row = (await session.execute(insert_stmt)).mappings().one()
                        return _row_to_notification(row)
                except IntegrityError:
                    if record.idempotency_key is not None:
                        existing_stmt = select(notifications_table).where(
                            and_(
                                notifications_table.c.recipient_channel
                                == record.recipient_channel.value,
                                notifications_table.c.recipient_user_ref
                                == record.recipient_user_ref,
                                notifications_table.c.idempotency_key == record.idempotency_key,
                            )
                        )
                        existing = (await session.execute(existing_stmt)).mappings().one_or_none()
                        if existing is not None:
                            return _row_to_notification(existing)
                    raise
        except ServiceUnavailableError:
            raise
        except (SQLAlchemyError, OSError, TimeoutError) as exc:
            _logger.error(
                "Failed to persist notification",
                extra={"context": {"error_type": type(exc).__name__}},
            )
            raise ServiceUnavailableError(
                "Database service is temporarily unavailable.",
                code="database_unavailable",
            ) from exc

    async def get_by_id(self, notification_id: UUID) -> NotificationRecord | None:
        """Fetch notification by primary UUID."""
        stmt = select(notifications_table).where(
            notifications_table.c.notification_id == notification_id
        )
        try:
            async with self._db.session_scope() as (session, _):
                row = (await session.execute(stmt)).mappings().one_or_none()
                return _row_to_notification(row) if row is not None else None
        except ServiceUnavailableError:
            raise
        except (SQLAlchemyError, OSError, TimeoutError) as exc:
            _logger.error(
                "Failed notification lookup",
                extra={"context": {"error_type": type(exc).__name__}},
            )
            raise ServiceUnavailableError(
                "Database service is temporarily unavailable.",
                code="database_unavailable",
            ) from exc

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
        """Update delivery state and error fields."""
        values: dict[str, object] = {
            "delivery_status": status.value,
            "attempt_count": attempt_count,
            "last_error_code": last_error_code,
            "last_error_detail": last_error_detail,
            "next_retry_at": _to_utc(next_retry_at) if next_retry_at is not None else None,
            "updated_at": _to_utc(updated_at),
        }
        if provider_message_id is not None:
            values["provider_message_id"] = provider_message_id
        if sent_at is not None:
            values["sent_at"] = _to_utc(sent_at)

        stmt = (
            update(notifications_table)
            .where(notifications_table.c.notification_id == notification_id)
            .values(**values)
            .returning(*notifications_table.c)
        )
        try:
            async with self._db.session_scope() as (session, _):
                row = (await session.execute(stmt)).mappings().one_or_none()
                if row is None:
                    raise NotFoundError(f"Notification '{notification_id}' was not found.")
                return _row_to_notification(row)
        except (ServiceUnavailableError, NotFoundError):
            raise
        except (SQLAlchemyError, OSError, TimeoutError) as exc:
            _logger.error(
                "Failed notification delivery update",
                extra={"context": {"error_type": type(exc).__name__}},
            )
            raise ServiceUnavailableError(
                "Database service is temporarily unavailable.",
                code="database_unavailable",
            ) from exc

    async def update_status_by_provider_message_id(
        self,
        *,
        provider_message_id: str,
        status: NotificationDeliveryStatus,
        error_code: str | None,
        updated_at: datetime,
    ) -> NotificationRecord | None:
        """Update delivery status matching provider_message_id."""
        stmt = (
            update(notifications_table)
            .where(notifications_table.c.provider_message_id == provider_message_id)
            .values(
                delivery_status=status.value,
                last_error_code=error_code,
                updated_at=_to_utc(updated_at),
            )
            .returning(*notifications_table.c)
        )
        try:
            async with self._db.session_scope() as (session, _):
                row = (await session.execute(stmt)).mappings().one_or_none()
                return _row_to_notification(row) if row is not None else None
        except ServiceUnavailableError:
            raise
        except (SQLAlchemyError, OSError, TimeoutError) as exc:
            _logger.error(
                "Failed provider delivery status update",
                extra={"context": {"error_type": type(exc).__name__}},
            )
            raise ServiceUnavailableError(
                "Database service is temporarily unavailable.",
                code="database_unavailable",
            ) from exc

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
        """Mark notification read respecting caller ownership and channel/complaint scope."""
        existing = await self.get_by_id(notification_id)
        if existing is None:
            raise NotFoundError(f"Notification '{notification_id}' was not found.")
        allowed_refs = {recipient_user_ref, *additional_refs}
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
                raise AuthorizationError("Notification queue item is outside caller department.")
        ts = _to_utc(read_at)
        stmt = (
            update(notifications_table)
            .where(notifications_table.c.notification_id == notification_id)
            .values(
                delivery_status=NotificationDeliveryStatus.READ.value,
                read_at=ts,
                updated_at=ts,
            )
            .returning(*notifications_table.c)
        )
        try:
            async with self._db.session_scope() as (session, _):
                row = (await session.execute(stmt)).mappings().one()
                return _row_to_notification(row)
        except ServiceUnavailableError:
            raise
        except (SQLAlchemyError, OSError, TimeoutError) as exc:
            _logger.error(
                "Failed marking notification as read",
                extra={"context": {"error_type": type(exc).__name__}},
            )
            raise ServiceUnavailableError(
                "Database service is temporarily unavailable.",
                code="database_unavailable",
            ) from exc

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
        """List notifications owned by caller within channel and complaint scope newest first."""
        allowed_refs = list(dict.fromkeys([recipient_user_ref, *additional_refs]))
        conditions: list[ColumnElement[bool]] = [
            notifications_table.c.recipient_user_ref.in_(allowed_refs)
        ]
        if recipient_channel is not None:
            conditions.append(notifications_table.c.recipient_channel == recipient_channel.value)
        if unread_only:
            conditions.append(notifications_table.c.read_at.is_(None))
        if originating_channel is not None:
            conditions.append(
                notifications_table.c.metadata["originating_channel"].astext
                == originating_channel.value
            )
        if scoped_complaint_id is not None:
            conditions.append(notifications_table.c.complaint_id == scoped_complaint_id)
        if department_code is not None:
            dept_norm = department_code.strip().lower()
            conditions.append(
                or_(
                    not_(
                        notifications_table.c.recipient_user_ref.in_(
                            ("officer-queue", "supervisor-queue")
                        )
                    ),
                    notifications_table.c.metadata["department_code"].astext == dept_norm,
                )
            )
        stmt = (
            select(notifications_table)
            .where(and_(*conditions))
            .order_by(desc(notifications_table.c.created_at))
            .limit(limit)
            .offset(offset)
        )
        try:
            async with self._db.session_scope() as (session, _):
                rows = (await session.execute(stmt)).mappings().all()
                return tuple(_row_to_notification(r) for r in rows)
        except ServiceUnavailableError:
            raise
        except (SQLAlchemyError, OSError, TimeoutError) as exc:
            _logger.error(
                "Failed listing notifications",
                extra={"context": {"error_type": type(exc).__name__}},
            )
            raise ServiceUnavailableError(
                "Database service is temporarily unavailable.",
                code="database_unavailable",
            ) from exc

    async def list_retryable(
        self, *, limit: int = 50, due_before: datetime | None = None
    ) -> tuple[NotificationRecord, ...]:
        """Fetch due failed/pending notifications using FOR UPDATE SKIP LOCKED and lease safely."""
        conds = [
            notifications_table.c.delivery_status.in_(["failed", "pending"]),
            notifications_table.c.attempt_count < notifications_table.c.max_attempts,
        ]
        due_utc = _to_utc(due_before) if due_before is not None else None
        if due_utc is not None:
            conds.append(
                or_(
                    notifications_table.c.next_retry_at.is_(None),
                    notifications_table.c.next_retry_at <= due_utc,
                )
            )
        stmt = (
            select(notifications_table)
            .where(and_(*conds))
            .order_by(notifications_table.c.created_at.asc())
            .limit(limit)
            .with_for_update(skip_locked=True)
        )
        try:
            async with self._db.session_scope() as (session, _):
                rows = (await session.execute(stmt)).mappings().all()
                records = tuple(_row_to_notification(r) for r in rows)
                if records and due_utc is not None:
                    lease_until = due_utc + timedelta(seconds=30)
                    ids = [rec.notification_id for rec in records]
                    await session.execute(
                        update(notifications_table)
                        .where(notifications_table.c.notification_id.in_(ids))
                        .values(next_retry_at=lease_until)
                    )
                    records = tuple(
                        rec.model_copy(update={"next_retry_at": lease_until}) for rec in records
                    )
                return records
        except ServiceUnavailableError:
            raise
        except (SQLAlchemyError, OSError, TimeoutError) as exc:
            _logger.error(
                "Failed querying retryable notifications",
                extra={"context": {"error_type": type(exc).__name__}},
            )
            raise ServiceUnavailableError(
                "Database service is temporarily unavailable.",
                code="database_unavailable",
            ) from exc

    async def count_failed(self) -> int:
        """Return count of failed notifications."""
        stmt = (
            select(func.count())
            .select_from(notifications_table)
            .where(notifications_table.c.delivery_status == "failed")
        )
        try:
            async with self._db.session_scope() as (session, _):
                val = (await session.execute(stmt)).scalar_one()
                return int(val or 0)
        except ServiceUnavailableError:
            raise
        except (SQLAlchemyError, OSError, TimeoutError) as exc:
            _logger.error(
                "Failed notification failure count",
                extra={"context": {"error_type": type(exc).__name__}},
            )
            raise ServiceUnavailableError(
                "Database service is temporarily unavailable.",
                code="database_unavailable",
            ) from exc

    async def get_preferences(
        self,
        *,
        channel: Channel,
        user_ref: str,
    ) -> NotificationPreferenceRecord | None:
        """Fetch persisted notification preferences."""
        stmt = select(notification_preferences_table).where(
            and_(
                notification_preferences_table.c.channel == channel.value,
                notification_preferences_table.c.user_ref == user_ref,
            )
        )
        try:
            async with self._db.session_scope() as (session, _):
                row = (await session.execute(stmt)).mappings().one_or_none()
                return _row_to_preferences(row) if row is not None else None
        except ServiceUnavailableError:
            raise
        except (SQLAlchemyError, OSError, TimeoutError) as exc:
            _logger.error(
                "Failed reading notification preferences",
                extra={"context": {"error_type": type(exc).__name__}},
            )
            raise ServiceUnavailableError(
                "Database service is temporarily unavailable.",
                code="database_unavailable",
            ) from exc

    async def upsert_preferences(
        self,
        record: NotificationPreferenceRecord,
    ) -> NotificationPreferenceRecord:
        """Upsert notification preferences."""
        insert_stmt = pg_insert(notification_preferences_table).values(
            id=record.id,
            channel=record.channel.value,
            user_ref=record.user_ref,
            preferred_language=record.preferred_language.value,
            in_app_enabled=record.in_app_enabled,
            telegram_enabled=record.telegram_enabled,
            whatsapp_enabled=record.whatsapp_enabled,
            email_enabled=record.email_enabled,
            sms_enabled=record.sms_enabled,
            updated_at=record.updated_at,
        )
        upsert_stmt = insert_stmt.on_conflict_do_update(
            constraint="uq_notification_prefs_channel_user",
            set_={
                "preferred_language": insert_stmt.excluded.preferred_language,
                "in_app_enabled": insert_stmt.excluded.in_app_enabled,
                "telegram_enabled": insert_stmt.excluded.telegram_enabled,
                "whatsapp_enabled": insert_stmt.excluded.whatsapp_enabled,
                "email_enabled": insert_stmt.excluded.email_enabled,
                "sms_enabled": insert_stmt.excluded.sms_enabled,
                "updated_at": insert_stmt.excluded.updated_at,
            },
        ).returning(*notification_preferences_table.c)
        try:
            async with self._db.session_scope() as (session, _):
                row = (await session.execute(upsert_stmt)).mappings().one()
                return _row_to_preferences(row)
        except ServiceUnavailableError:
            raise
        except (SQLAlchemyError, OSError, TimeoutError) as exc:
            _logger.error(
                "Failed upserting notification preferences",
                extra={"context": {"error_type": type(exc).__name__}},
            )
            raise ServiceUnavailableError(
                "Database service is temporarily unavailable.",
                code="database_unavailable",
            ) from exc


def _row_to_challenge(row: RowMapping) -> CitizenChallengeRecord:
    return CitizenChallengeRecord(
        challenge_id=(
            row["challenge_id"]
            if isinstance(row["challenge_id"], UUID)
            else UUID(str(row["challenge_id"]))
        ),
        complaint_id=str(row["complaint_id"]),
        originating_channel=Channel(str(row["originating_channel"])),
        channel_user_ref=str(row["channel_user_ref"]),
        code_hash=str(row["code_hash"]),
        attempt_count=int(row["attempt_count"]),
        max_attempts=int(row["max_attempts"]),
        expires_at=_to_utc(row["expires_at"]),
        consumed_at=_to_utc(row["consumed_at"]) if row["consumed_at"] is not None else None,
        invalidated_at=(
            _to_utc(row["invalidated_at"]) if row["invalidated_at"] is not None else None
        ),
        created_at=_to_utc(row["created_at"]),
    )


def _row_to_worker_heartbeat(row: RowMapping) -> WorkerHeartbeatRecord:
    return WorkerHeartbeatRecord(
        worker_name=str(row["worker_name"]),
        status=str(row["status"]),
        last_heartbeat=_to_utc(row["last_heartbeat"]),
        iterations=int(row["iterations"]),
        notifications_retried=int(row["notifications_retried"]),
        recommendations_refreshed=int(row["recommendations_refreshed"]),
        updated_at=_to_utc(row["updated_at"]),
    )


class PostgreSQLCitizenChallengeRepository:
    """Durable PostgreSQL store for short-lived, single-use citizen challenges."""

    def __init__(self, db_manager: DatabaseManager) -> None:
        self._db = db_manager

    async def create(self, challenge: CitizenChallengeRecord) -> CitizenChallengeRecord:
        """Persist hashed challenge row."""
        stmt = (
            pg_insert(citizen_verification_challenges_table)
            .values(
                challenge_id=challenge.challenge_id,
                complaint_id=challenge.complaint_id,
                originating_channel=challenge.originating_channel.value,
                channel_user_ref=challenge.channel_user_ref,
                code_hash=challenge.code_hash,
                attempt_count=challenge.attempt_count,
                max_attempts=challenge.max_attempts,
                expires_at=_to_utc(challenge.expires_at),
                consumed_at=_to_utc(challenge.consumed_at) if challenge.consumed_at else None,
                invalidated_at=(
                    _to_utc(challenge.invalidated_at) if challenge.invalidated_at else None
                ),
                created_at=_to_utc(challenge.created_at),
            )
            .returning(*citizen_verification_challenges_table.c)
        )
        try:
            async with self._db.session_scope() as (session, _):
                row = (await session.execute(stmt)).mappings().one()
                return _row_to_challenge(row)
        except ServiceUnavailableError:
            raise
        except (SQLAlchemyError, OSError, TimeoutError) as exc:
            _logger.error(
                "Failed persisting citizen verification challenge",
                extra={"context": {"error_type": type(exc).__name__}},
            )
            raise ServiceUnavailableError(
                "Database service is temporarily unavailable.",
                code="database_unavailable",
            ) from exc

    async def invalidate_active_for_subject(
        self,
        *,
        complaint_id: str,
        originating_channel: Channel,
        channel_user_ref: str,
        invalidated_at: datetime,
    ) -> None:
        """Invalidate prior unconsumed active challenges for the same citizen & complaint."""
        ts = _to_utc(invalidated_at)
        stmt = (
            update(citizen_verification_challenges_table)
            .where(
                and_(
                    citizen_verification_challenges_table.c.complaint_id
                    == complaint_id.strip().upper(),
                    citizen_verification_challenges_table.c.originating_channel
                    == originating_channel.value,
                    citizen_verification_challenges_table.c.channel_user_ref == channel_user_ref,
                    citizen_verification_challenges_table.c.consumed_at.is_(None),
                    citizen_verification_challenges_table.c.invalidated_at.is_(None),
                )
            )
            .values(invalidated_at=ts)
        )
        try:
            async with self._db.session_scope() as (session, _):
                await session.execute(stmt)
        except ServiceUnavailableError:
            raise
        except (SQLAlchemyError, OSError, TimeoutError) as exc:
            _logger.error(
                "Failed invalidating prior citizen verification challenges",
                extra={"context": {"error_type": type(exc).__name__}},
            )
            raise ServiceUnavailableError(
                "Database service is temporarily unavailable.",
                code="database_unavailable",
            ) from exc

    async def get_by_id(self, challenge_id: UUID) -> CitizenChallengeRecord | None:
        """Fetch challenge by UUID."""
        stmt = select(citizen_verification_challenges_table).where(
            citizen_verification_challenges_table.c.challenge_id == challenge_id
        )
        try:
            async with self._db.session_scope() as (session, _):
                row = (await session.execute(stmt)).mappings().one_or_none()
                return _row_to_challenge(row) if row is not None else None
        except ServiceUnavailableError:
            raise
        except (SQLAlchemyError, OSError, TimeoutError) as exc:
            _logger.error(
                "Failed reading citizen verification challenge",
                extra={"context": {"error_type": type(exc).__name__}},
            )
            raise ServiceUnavailableError(
                "Database service is temporarily unavailable.",
                code="database_unavailable",
            ) from exc

    async def increment_failed_attempt(
        self,
        *,
        challenge_id: UUID,
        max_attempts: int,
        attempted_at: datetime,
    ) -> CitizenChallengeRecord:
        """Atomically increment attempt count and invalidate if attempt limit reached."""
        ts = _to_utc(attempted_at)
        inc_only = (
            update(citizen_verification_challenges_table)
            .where(citizen_verification_challenges_table.c.challenge_id == challenge_id)
            .values(attempt_count=citizen_verification_challenges_table.c.attempt_count + 1)
            .returning(*citizen_verification_challenges_table.c)
        )
        try:
            async with self._db.session_scope() as (session, _):
                row = (await session.execute(inc_only)).mappings().one_or_none()
                if row is None:
                    raise NotFoundError(f"Challenge '{challenge_id}' was not found.")
                if int(row["attempt_count"]) >= max_attempts and row["invalidated_at"] is None:
                    row = (
                        (
                            await session.execute(
                                update(citizen_verification_challenges_table)
                                .where(
                                    citizen_verification_challenges_table.c.challenge_id
                                    == challenge_id
                                )
                                .values(invalidated_at=ts)
                                .returning(*citizen_verification_challenges_table.c)
                            )
                        )
                        .mappings()
                        .one()
                    )
                return _row_to_challenge(row)
        except (ServiceUnavailableError, NotFoundError):
            raise
        except (SQLAlchemyError, OSError, TimeoutError) as exc:
            _logger.error(
                "Failed incrementing citizen challenge attempt counter",
                extra={"context": {"error_type": type(exc).__name__}},
            )
            raise ServiceUnavailableError(
                "Database service is temporarily unavailable.",
                code="database_unavailable",
            ) from exc

    async def mark_consumed(
        self,
        *,
        challenge_id: UUID,
        consumed_at: datetime,
    ) -> CitizenChallengeRecord | None:
        """Atomically consume active unconsumed challenge; return None if already used/expired."""
        ts = _to_utc(consumed_at)
        stmt = (
            update(citizen_verification_challenges_table)
            .where(
                and_(
                    citizen_verification_challenges_table.c.challenge_id == challenge_id,
                    citizen_verification_challenges_table.c.consumed_at.is_(None),
                    citizen_verification_challenges_table.c.invalidated_at.is_(None),
                    citizen_verification_challenges_table.c.expires_at >= ts,
                )
            )
            .values(consumed_at=ts)
            .returning(*citizen_verification_challenges_table.c)
        )
        try:
            async with self._db.session_scope() as (session, _):
                row = (await session.execute(stmt)).mappings().one_or_none()
                return _row_to_challenge(row) if row is not None else None
        except ServiceUnavailableError:
            raise
        except (SQLAlchemyError, OSError, TimeoutError) as exc:
            _logger.error(
                "Failed consuming citizen challenge",
                extra={"context": {"error_type": type(exc).__name__}},
            )
            raise ServiceUnavailableError(
                "Database service is temporarily unavailable.",
                code="database_unavailable",
            ) from exc


class PostgreSQLWorkerHeartbeatRepository:
    """PostgreSQL store for cross-process worker heartbeats surfaced in /api/v1/ops/status."""

    def __init__(self, db_manager: DatabaseManager) -> None:
        self._db = db_manager

    async def upsert_heartbeat(self, record: WorkerHeartbeatRecord) -> WorkerHeartbeatRecord:
        """Persist worker heartbeat atomically."""
        insert_stmt = pg_insert(worker_heartbeats_table).values(
            worker_name=record.worker_name,
            status=record.status,
            last_heartbeat=_to_utc(record.last_heartbeat),
            iterations=record.iterations,
            notifications_retried=record.notifications_retried,
            recommendations_refreshed=record.recommendations_refreshed,
            updated_at=_to_utc(record.updated_at),
        )
        upsert_stmt = insert_stmt.on_conflict_do_update(
            index_elements=[worker_heartbeats_table.c.worker_name],
            set_={
                "status": insert_stmt.excluded.status,
                "last_heartbeat": insert_stmt.excluded.last_heartbeat,
                "iterations": insert_stmt.excluded.iterations,
                "notifications_retried": insert_stmt.excluded.notifications_retried,
                "recommendations_refreshed": insert_stmt.excluded.recommendations_refreshed,
                "updated_at": insert_stmt.excluded.updated_at,
            },
        ).returning(*worker_heartbeats_table.c)
        try:
            async with self._db.session_scope() as (session, _):
                row = (await session.execute(upsert_stmt)).mappings().one()
                return _row_to_worker_heartbeat(row)
        except ServiceUnavailableError:
            raise
        except (SQLAlchemyError, OSError, TimeoutError) as exc:
            _logger.error(
                "Failed upserting worker heartbeat",
                extra={"context": {"error_type": type(exc).__name__}},
            )
            raise ServiceUnavailableError(
                "Database service is temporarily unavailable.",
                code="database_unavailable",
            ) from exc

    async def get_latest(self, worker_name: str = "default") -> WorkerHeartbeatRecord | None:
        """Retrieve latest heartbeat for worker_name."""
        stmt = select(worker_heartbeats_table).where(
            worker_heartbeats_table.c.worker_name == worker_name
        )
        try:
            async with self._db.session_scope() as (session, _):
                row = (await session.execute(stmt)).mappings().one_or_none()
                return _row_to_worker_heartbeat(row) if row is not None else None
        except ServiceUnavailableError:
            raise
        except (SQLAlchemyError, OSError, TimeoutError) as exc:
            _logger.error(
                "Failed reading worker heartbeat",
                extra={"context": {"error_type": type(exc).__name__}},
            )
            raise ServiceUnavailableError(
                "Database service is temporarily unavailable.",
                code="database_unavailable",
            ) from exc
