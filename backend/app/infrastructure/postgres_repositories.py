"""PostgreSQL repository, audit sink, and conversation store implementations."""

from __future__ import annotations

import asyncio
import hashlib
import logging
from collections.abc import AsyncIterator, Mapping
from contextlib import asynccontextmanager
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID, uuid4

from sqlalchemy import and_, delete, desc, select, update
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.engine import RowMapping
from sqlalchemy.exc import IntegrityError, SQLAlchemyError

from app.channels.telegram.conversation import ACTIVE_DRAFT_STATES, ConversationSession
from app.core.errors import (
    ConflictError,
    NotFoundError,
    ServiceUnavailableError,
    ValidationAppError,
)
from app.core.logging import APP_LOGGER_NAME
from app.core.security import redact_sensitive_fields
from app.database.engine import DatabaseManager
from app.database.tables import (
    audit_logs_table,
    categories_table,
    complaints_table,
    conversation_sessions_table,
)
from app.models.audit import AuditEntry
from app.models.complaint import CategoryOption, ComplaintRecord
from app.models.enums import (
    ActorType,
    Channel,
    ComplaintStatus,
    Language,
    RoutingStatus,
    SentimentLabel,
    UrgencyLevel,
)

_repo_logger = logging.getLogger(f"{APP_LOGGER_NAME}.repositories")

_PROHIBITED_AUDIT_METADATA_KEYS: frozenset[str] = frozenset(
    {"description", "complaint_description", "raw_description", "draft_payload"}
)


def _strip_prohibited_nested(value: Any) -> Any:
    if isinstance(value, Mapping):
        return {
            k: _strip_prohibited_nested(v)
            for k, v in value.items()
            if str(k).strip().lower() not in _PROHIBITED_AUDIT_METADATA_KEYS
        }
    if isinstance(value, list):
        return [_strip_prohibited_nested(item) for item in value]
    if isinstance(value, tuple):
        return [_strip_prohibited_nested(item) for item in value]
    return value


def _sanitize_audit_metadata(metadata: Mapping[str, Any]) -> dict[str, Any]:
    """Redact secrets/PII and drop unrestricted description keys recursively."""
    redacted = redact_sensitive_fields(metadata)
    stripped = _strip_prohibited_nested(redacted)
    return stripped if isinstance(stripped, dict) else {}


def _to_utc(dt: datetime) -> datetime:
    if dt.tzinfo is None:
        return dt.replace(tzinfo=UTC)
    return dt.astimezone(UTC)


def _advisory_lock_key(channel: Channel, user_key: str) -> int:
    digest = hashlib.sha256(f"{channel.value}:{user_key}".encode()).digest()[:8]
    return int.from_bytes(digest, byteorder="big", signed=True)


def _row_to_category(row: RowMapping) -> CategoryOption:
    return CategoryOption(
        code=str(row["code"]),
        labels={
            Language.EN: str(row["label_en"]),
            Language.HI: str(row["label_hi"]),
            Language.MR: str(row["label_mr"]),
        },
    )


def _row_to_complaint(row: RowMapping) -> ComplaintRecord:
    raw_dispute = row.get("dispute_count")
    return ComplaintRecord(
        complaint_id=str(row["complaint_id"]),
        originating_channel=Channel(str(row["channel"])),
        channel_user_ref=str(row["channel_user_key"]),
        channel_identity_verified=bool(row["channel_identity_verified"]),
        language=Language(str(row["language"])),
        category_code=str(row["category_code"]),
        category_label=str(row["category_label"]),
        description=str(row["description"]),
        location=str(row["location"]),
        urgency=UrgencyLevel(str(row["urgency"])),
        status=ComplaintStatus(str(row["status"])),
        confirmed_by_submitter=bool(row["confirmed_by_submitter"]),
        idempotency_key=(
            str(row["submission_idempotency_key"])
            if row["submission_idempotency_key"] is not None
            else None
        ),
        assigned_department_code=(
            str(row["assigned_department_code"])
            if row.get("assigned_department_code") is not None
            else None
        ),
        assigned_officer_id=(
            str(row["assigned_officer_id"]) if row.get("assigned_officer_id") is not None else None
        ),
        assigned_at=_to_utc(row["assigned_at"]) if row.get("assigned_at") is not None else None,
        resolution_summary=(
            str(row["resolution_summary"]) if row.get("resolution_summary") is not None else None
        ),
        resolution_proposed_by=(
            str(row["resolution_proposed_by"])
            if row.get("resolution_proposed_by") is not None
            else None
        ),
        resolution_proposed_at=(
            _to_utc(row["resolution_proposed_at"])
            if row.get("resolution_proposed_at") is not None
            else None
        ),
        citizen_resolution_confirmed_at=(
            _to_utc(row["citizen_resolution_confirmed_at"])
            if row.get("citizen_resolution_confirmed_at") is not None
            else None
        ),
        dispute_count=int(raw_dispute) if raw_dispute is not None else 0,
        last_disputed_at=(
            _to_utc(row["last_disputed_at"]) if row.get("last_disputed_at") is not None else None
        ),
        last_dispute_reason=(
            str(row["last_dispute_reason"]) if row.get("last_dispute_reason") is not None else None
        ),
        sentiment_label=(
            SentimentLabel(str(row["sentiment_label"]))
            if row.get("sentiment_label") is not None
            else None
        ),
        sentiment_confidence=(
            float(row["sentiment_confidence"])
            if row.get("sentiment_confidence") is not None
            else None
        ),
        sentiment_provider=(
            str(row["sentiment_provider"]) if row.get("sentiment_provider") is not None else None
        ),
        sentiment_analyzed_at=(
            _to_utc(row["sentiment_analyzed_at"])
            if row.get("sentiment_analyzed_at") is not None
            else None
        ),
        routing_status=RoutingStatus(
            str(row["routing_status"])
            if row.get("routing_status") is not None
            else RoutingStatus.PENDING_ROUTING.value
        ),
        routing_failure_reason=(
            str(row["routing_failure_reason"])
            if row.get("routing_failure_reason") is not None
            else None
        ),
        version=int(row["version"]) if row.get("version") is not None else 1,
        created_at=_to_utc(row["created_at"]),
        updated_at=_to_utc(row["updated_at"]),
    )


def _row_to_audit_entry(row: RowMapping) -> AuditEntry:
    raw_entity_type = str(row["entity_type"])
    raw_entity_id = row["entity_id"]
    complaint_id = (
        str(raw_entity_id) if raw_entity_type == "complaint" and raw_entity_id is not None else None
    )
    raw_metadata = row["metadata"] if isinstance(row["metadata"], dict) else {}
    return AuditEntry(
        audit_id=row["id"] if isinstance(row["id"], UUID) else UUID(str(row["id"])),
        complaint_id=complaint_id,
        actor_type=ActorType(str(row["actor_type"])),
        actor_id=str(row["actor_id"]),
        action=str(row["action"]),
        timestamp=_to_utc(row["created_at"]),
        reason=str(row["reason"]) if row["reason"] is not None else None,
        component_id=str(row["component_id"]) if row["component_id"] is not None else None,
        confidence=float(row["confidence"]) if row["confidence"] is not None else None,
        request_id=str(row["request_id"]) if row["request_id"] is not None else None,
        metadata=dict(raw_metadata),
    )


def _row_to_session(row: RowMapping) -> ConversationSession:
    payload = row["draft_payload"] if isinstance(row["draft_payload"], dict) else {}
    raw_urgency = payload.get("urgency")
    urgency = UrgencyLevel(str(raw_urgency)) if raw_urgency is not None else None
    raw_lang = row["selected_language"]
    language = Language(str(raw_lang)) if raw_lang is not None else None
    raw_missing = payload.get("missing_fields")
    missing_fields = (
        tuple(str(item) for item in raw_missing) if isinstance(raw_missing, list) else ()
    )
    raw_mode = str(payload.get("intake_mode", "manual"))
    intake_mode: Any = "ai" if raw_mode == "ai" else "manual"
    return ConversationSession(
        user_key=str(row["channel_user_key"]),
        state=row["current_state"],
        intake_mode=intake_mode,
        language=language,
        description=payload.get("description"),
        original_message=payload.get("original_message"),
        ai_summary=payload.get("ai_summary"),
        ai_decision_id=payload.get("ai_decision_id"),
        ai_requires_human_review=payload.get("ai_requires_human_review"),
        ai_identity_hiding=payload.get("ai_identity_hiding"),
        missing_fields=missing_fields,
        pending_clarification_field=payload.get("pending_clarification_field"),
        clarification_count=int(payload.get("clarification_count", 0)),
        reported_duration=payload.get("reported_duration"),
        category_code=payload.get("category_code"),
        category_label=payload.get("category_label"),
        location=payload.get("location"),
        urgency=urgency,
        submission_idempotency_key=(
            str(row["submission_idempotency_key"])
            if row["submission_idempotency_key"] is not None
            else None
        ),
        completed_complaint_id=payload.get("completed_complaint_id"),
        return_to_confirmation=bool(payload.get("return_to_confirmation", False)),
        created_at=_to_utc(row["created_at"]),
        updated_at=_to_utc(row["updated_at"]),
    )


class PostgreSQLCategoryRepository:
    """PostgreSQL CategoryRepository reading active seeded/configured categories."""

    def __init__(self, db_manager: DatabaseManager) -> None:
        self._db = db_manager

    async def list_categories(self) -> tuple[CategoryOption, ...]:
        """Return active categories ordered by sort_order, code."""
        stmt = (
            select(
                categories_table.c.code,
                categories_table.c.label_en,
                categories_table.c.label_hi,
                categories_table.c.label_mr,
            )
            .where(categories_table.c.is_active.is_(True))
            .order_by(categories_table.c.sort_order.asc(), categories_table.c.code.asc())
        )
        try:
            async with self._db.session_scope() as (session, _):
                rows = (await session.execute(stmt)).mappings().all()
                return tuple(_row_to_category(row) for row in rows)
        except ServiceUnavailableError:
            raise
        except (SQLAlchemyError, OSError, TimeoutError) as exc:
            _repo_logger.error(
                "Failed to list categories from PostgreSQL",
                extra={"context": {"error_type": type(exc).__name__}},
            )
            raise ServiceUnavailableError(
                "Database service is temporarily unavailable.",
                code="database_unavailable",
            ) from exc

    async def get_by_code(self, code: str) -> CategoryOption | None:
        """Fetch an active category by normalized code."""
        normalized = code.strip().lower()
        stmt = select(
            categories_table.c.code,
            categories_table.c.label_en,
            categories_table.c.label_hi,
            categories_table.c.label_mr,
        ).where(
            and_(
                categories_table.c.code == normalized,
                categories_table.c.is_active.is_(True),
            )
        )
        try:
            async with self._db.session_scope() as (session, _):
                row = (await session.execute(stmt)).mappings().one_or_none()
                return _row_to_category(row) if row is not None else None
        except ServiceUnavailableError:
            raise
        except (SQLAlchemyError, OSError, TimeoutError) as exc:
            _repo_logger.error(
                "Failed to fetch category from PostgreSQL",
                extra={"context": {"error_type": type(exc).__name__}},
            )
            raise ServiceUnavailableError(
                "Database service is temporarily unavailable.",
                code="database_unavailable",
            ) from exc


class PostgreSQLComplaintRepository:
    """Durable PostgreSQL ComplaintRepository with DB-enforced idempotency."""

    def __init__(self, db_manager: DatabaseManager) -> None:
        self._db = db_manager

    async def create(self, record: ComplaintRecord) -> ComplaintRecord:
        """Persist complaint atomically, handling DB unique idempotency conflicts safely."""
        try:
            async with self._db.session_scope() as (session, _):
                if record.idempotency_key is not None:
                    existing = await self._fetch_by_idempotency(
                        session,
                        originating_channel=record.originating_channel,
                        channel_user_ref=record.channel_user_ref,
                        idempotency_key=record.idempotency_key,
                    )
                    if existing is not None:
                        return existing

                insert_stmt = (
                    complaints_table.insert()
                    .values(
                        id=uuid4(),
                        complaint_id=record.complaint_id,
                        channel=record.originating_channel.value,
                        channel_user_key=record.channel_user_ref,
                        channel_identity_verified=record.channel_identity_verified,
                        language=record.language.value,
                        category_code=record.category_code,
                        category_label=record.category_label,
                        description=record.description,
                        location=record.location,
                        urgency=record.urgency.value,
                        status=record.status.value,
                        confirmed_by_submitter=record.confirmed_by_submitter,
                        submission_idempotency_key=record.idempotency_key,
                        routing_status=record.routing_status.value,
                        routing_failure_reason=record.routing_failure_reason,
                        version=record.version,
                        created_at=record.created_at,
                        updated_at=record.updated_at,
                    )
                    .returning(*complaints_table.c)
                )

                try:
                    async with session.begin_nested():
                        row = (await session.execute(insert_stmt)).mappings().one()
                        return _row_to_complaint(row)
                except IntegrityError as exc:
                    if record.idempotency_key is not None:
                        existing = await self._fetch_by_idempotency(
                            session,
                            originating_channel=record.originating_channel,
                            channel_user_ref=record.channel_user_ref,
                            idempotency_key=record.idempotency_key,
                        )
                        if existing is not None:
                            return existing

                    orig_msg = str(getattr(exc, "orig", exc)).lower()
                    if "uq_complaints_complaint_id" in orig_msg:
                        raise ConflictError(
                            f"Complaint ID '{record.complaint_id}' already exists.",
                            code="duplicate_complaint_id",
                        ) from exc
                    if "fk_complaints_category_code" in orig_msg:
                        raise ValidationAppError(
                            f"Unsupported grievance category '{record.category_code}'.",
                            code="invalid_category",
                        ) from exc
                    raise ValidationAppError(
                        "Complaint record violated database integrity constraints.",
                        code="complaint_integrity_error",
                    ) from exc
        except (ServiceUnavailableError, ConflictError, ValidationAppError):
            raise
        except (SQLAlchemyError, OSError, TimeoutError) as exc:
            _repo_logger.error(
                "Failed to persist complaint in PostgreSQL",
                extra={"context": {"error_type": type(exc).__name__}},
            )
            raise ServiceUnavailableError(
                "Database service is temporarily unavailable.",
                code="database_unavailable",
            ) from exc

    async def _fetch_by_idempotency(
        self,
        session: Any,
        *,
        originating_channel: Channel,
        channel_user_ref: str,
        idempotency_key: str,
    ) -> ComplaintRecord | None:
        stmt = select(complaints_table).where(
            and_(
                complaints_table.c.channel == originating_channel.value,
                complaints_table.c.channel_user_key == channel_user_ref,
                complaints_table.c.submission_idempotency_key == idempotency_key,
            )
        )
        row = (await session.execute(stmt)).mappings().one_or_none()
        return _row_to_complaint(row) if row is not None else None

    async def get_by_id(self, complaint_id: str) -> ComplaintRecord | None:
        """Retrieve complaint by canonical ID, or None if absent."""
        stmt = select(complaints_table).where(complaints_table.c.complaint_id == complaint_id)
        try:
            async with self._db.session_scope() as (session, _):
                row = (await session.execute(stmt)).mappings().one_or_none()
                return _row_to_complaint(row) if row is not None else None
        except ServiceUnavailableError:
            raise
        except (SQLAlchemyError, OSError, TimeoutError) as exc:
            _repo_logger.error(
                "Failed to retrieve complaint by ID",
                extra={"context": {"error_type": type(exc).__name__}},
            )
            raise ServiceUnavailableError(
                "Database service is temporarily unavailable.",
                code="database_unavailable",
            ) from exc

    async def get_by_idempotency_key(
        self,
        *,
        originating_channel: Channel,
        channel_user_ref: str,
        idempotency_key: str,
    ) -> ComplaintRecord | None:
        """Retrieve complaint matching (channel, channel_user_key, idempotency_key)."""
        try:
            async with self._db.session_scope() as (session, _):
                return await self._fetch_by_idempotency(
                    session,
                    originating_channel=originating_channel,
                    channel_user_ref=channel_user_ref,
                    idempotency_key=idempotency_key,
                )
        except ServiceUnavailableError:
            raise
        except (SQLAlchemyError, OSError, TimeoutError) as exc:
            _repo_logger.error(
                "Failed idempotency lookup in PostgreSQL",
                extra={"context": {"error_type": type(exc).__name__}},
            )
            raise ServiceUnavailableError(
                "Database service is temporarily unavailable.",
                code="database_unavailable",
            ) from exc

    async def list_by_channel_user(
        self,
        *,
        originating_channel: Channel,
        channel_user_ref: str,
        limit: int = 50,
        offset: int = 0,
    ) -> tuple[ComplaintRecord, ...]:
        """List ownership-scoped complaints ordered newest first with pagination."""
        if limit < 1 or offset < 0:
            raise ValidationAppError("Pagination bounds must satisfy limit >= 1 and offset >= 0.")
        stmt = (
            select(complaints_table)
            .where(
                and_(
                    complaints_table.c.channel == originating_channel.value,
                    complaints_table.c.channel_user_key == channel_user_ref,
                )
            )
            .order_by(desc(complaints_table.c.created_at), desc(complaints_table.c.id))
            .limit(limit)
            .offset(offset)
        )
        try:
            async with self._db.session_scope() as (session, _):
                rows = (await session.execute(stmt)).mappings().all()
                return tuple(_row_to_complaint(row) for row in rows)
        except ServiceUnavailableError:
            raise
        except (SQLAlchemyError, OSError, TimeoutError) as exc:
            _repo_logger.error(
                "Failed to list complaints from PostgreSQL",
                extra={"context": {"error_type": type(exc).__name__}},
            )
            raise ServiceUnavailableError(
                "Database service is temporarily unavailable.",
                code="database_unavailable",
            ) from exc

    async def update_status(
        self,
        *,
        complaint_id: str,
        new_status: ComplaintStatus,
        updated_at: datetime,
    ) -> ComplaintRecord:
        """Persist a complaint status transition."""
        if updated_at.tzinfo is None:
            raise ValidationAppError("updated_at timestamp must be timezone-aware.")
        stmt = (
            update(complaints_table)
            .where(complaints_table.c.complaint_id == complaint_id)
            .values(
                status=new_status.value,
                updated_at=updated_at.astimezone(UTC),
                version=complaints_table.c.version + 1,
            )
            .returning(*complaints_table.c)
        )
        try:
            async with self._db.session_scope() as (session, _):
                row = (await session.execute(stmt)).mappings().one_or_none()
                if row is None:
                    raise NotFoundError(f"Complaint '{complaint_id}' was not found.")
                return _row_to_complaint(row)
        except (ServiceUnavailableError, NotFoundError):
            raise
        except (SQLAlchemyError, OSError, TimeoutError) as exc:
            _repo_logger.error(
                "Failed to update complaint status in PostgreSQL",
                extra={"context": {"error_type": type(exc).__name__}},
            )
            raise ServiceUnavailableError(
                "Database service is temporarily unavailable.",
                code="database_unavailable",
            ) from exc

    async def list_filtered(
        self,
        *,
        search: str | None = None,
        category_code: str | None = None,
        assigned_department_code: str | None = None,
        assigned_officer_id: str | None = None,
        routing_status: RoutingStatus | None = None,
        status: ComplaintStatus | None = None,
        originating_channel: Channel | None = None,
        created_after: datetime | None = None,
        created_before: datetime | None = None,
        limit: int = 50,
        offset: int = 0,
    ) -> tuple[ComplaintRecord, ...]:
        """List operational complaints using indexed filters and newest-first ordering."""
        if limit < 1 or offset < 0:
            raise ValidationAppError("Pagination bounds must satisfy limit >= 1 and offset >= 0.")
        conditions = []
        if category_code and category_code.strip():
            conditions.append(complaints_table.c.category_code == category_code.strip().lower())
        if assigned_department_code and assigned_department_code.strip():
            conditions.append(
                complaints_table.c.assigned_department_code
                == assigned_department_code.strip().lower()
            )
        if assigned_officer_id and assigned_officer_id.strip():
            conditions.append(complaints_table.c.assigned_officer_id == assigned_officer_id.strip())
        if routing_status is not None:
            conditions.append(complaints_table.c.routing_status == routing_status.value)
        if status is not None:
            conditions.append(complaints_table.c.status == status.value)
        if originating_channel is not None:
            conditions.append(complaints_table.c.channel == originating_channel.value)
        if created_after is not None:
            conditions.append(complaints_table.c.created_at >= _to_utc(created_after))
        if created_before is not None:
            conditions.append(complaints_table.c.created_at <= _to_utc(created_before))
        if search and search.strip():
            escaped = search.strip().replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
            pattern = f"%{escaped}%"
            conditions.append(
                complaints_table.c.complaint_id.ilike(pattern, escape="\\")
                | complaints_table.c.description.ilike(pattern, escape="\\")
                | complaints_table.c.location.ilike(pattern, escape="\\")
                | complaints_table.c.category_label.ilike(pattern, escape="\\")
            )
        stmt = select(complaints_table)
        if conditions:
            stmt = stmt.where(and_(*conditions))
        stmt = (
            stmt.order_by(desc(complaints_table.c.created_at), desc(complaints_table.c.id))
            .limit(limit)
            .offset(offset)
        )
        try:
            async with self._db.session_scope() as (session, _):
                rows = (await session.execute(stmt)).mappings().all()
                return tuple(_row_to_complaint(row) for row in rows)
        except ServiceUnavailableError:
            raise
        except (SQLAlchemyError, OSError, TimeoutError) as exc:
            _repo_logger.error(
                "Failed filtered complaint query in PostgreSQL",
                extra={"context": {"error_type": type(exc).__name__}},
            )
            raise ServiceUnavailableError(
                "Database service is temporarily unavailable.",
                code="database_unavailable",
            ) from exc

    async def assign_complaint(
        self,
        *,
        complaint_id: str,
        department_code: str | None,
        officer_id: str | None,
        new_status: ComplaintStatus,
        assigned_at: datetime,
        routing_status: RoutingStatus | None = None,
        routing_failure_reason: str | None = None,
        expected_version: int | None = None,
    ) -> ComplaintRecord:
        """Persist assignment metadata and status update atomically under row lock."""
        ts = _to_utc(assigned_at)
        resolved_routing = routing_status or (
            RoutingStatus.ASSIGNED
            if department_code is not None and officer_id is not None
            else (
                RoutingStatus.AWAITING_OFFICER
                if department_code is not None
                else RoutingStatus.PENDING_ROUTING
            )
        )
        lock_stmt = (
            select(complaints_table.c.version)
            .where(complaints_table.c.complaint_id == complaint_id)
            .with_for_update()
        )
        try:
            async with self._db.session_scope() as (session, _):
                locked = (await session.execute(lock_stmt)).mappings().one_or_none()
                if locked is None:
                    raise NotFoundError(f"Complaint '{complaint_id}' was not found.")
                current_version = int(locked["version"])
                if expected_version is not None and current_version != expected_version:
                    raise ConflictError(
                        "Complaint was modified concurrently; please reload and retry.",
                        code="concurrent_modification",
                    )
                stmt = (
                    update(complaints_table)
                    .where(complaints_table.c.complaint_id == complaint_id)
                    .values(
                        assigned_department_code=department_code,
                        assigned_officer_id=officer_id,
                        assigned_at=(
                            ts if (department_code is not None or officer_id is not None) else None
                        ),
                        status=new_status.value,
                        routing_status=resolved_routing.value,
                        routing_failure_reason=routing_failure_reason,
                        updated_at=ts,
                        version=current_version + 1,
                    )
                    .returning(*complaints_table.c)
                )
                row = (await session.execute(stmt)).mappings().one()
                return _row_to_complaint(row)
        except (ServiceUnavailableError, NotFoundError, ConflictError):
            raise
        except IntegrityError as exc:
            raise ValidationAppError(
                "Complaint assignment violated database integrity constraints.",
                code="assignment_integrity_error",
            ) from exc
        except (SQLAlchemyError, OSError, TimeoutError) as exc:
            _repo_logger.error(
                "Failed to update complaint assignment in PostgreSQL",
                extra={"context": {"error_type": type(exc).__name__}},
            )
            raise ServiceUnavailableError(
                "Database service is temporarily unavailable.",
                code="database_unavailable",
            ) from exc

    async def reclassify_complaint(
        self,
        *,
        complaint_id: str,
        category_code: str,
        category_label: str,
        department_code: str | None,
        officer_id: str | None,
        new_status: ComplaintStatus,
        routing_status: RoutingStatus,
        routing_failure_reason: str | None,
        reclassified_at: datetime,
        expected_version: int | None = None,
    ) -> ComplaintRecord:
        """Persist category reclassification and resulting routing under row lock."""
        ts = _to_utc(reclassified_at)
        lock_stmt = (
            select(complaints_table.c.version)
            .where(complaints_table.c.complaint_id == complaint_id)
            .with_for_update()
        )
        try:
            async with self._db.session_scope() as (session, _):
                locked = (await session.execute(lock_stmt)).mappings().one_or_none()
                if locked is None:
                    raise NotFoundError(f"Complaint '{complaint_id}' was not found.")
                current_version = int(locked["version"])
                if expected_version is not None and current_version != expected_version:
                    raise ConflictError(
                        "Complaint was modified concurrently; please reload and retry.",
                        code="concurrent_modification",
                    )
                stmt = (
                    update(complaints_table)
                    .where(complaints_table.c.complaint_id == complaint_id)
                    .values(
                        category_code=category_code.strip().lower(),
                        category_label=category_label.strip(),
                        assigned_department_code=department_code,
                        assigned_officer_id=officer_id,
                        assigned_at=(
                            ts if (department_code is not None or officer_id is not None) else None
                        ),
                        status=new_status.value,
                        routing_status=routing_status.value,
                        routing_failure_reason=routing_failure_reason,
                        updated_at=ts,
                        version=current_version + 1,
                    )
                    .returning(*complaints_table.c)
                )
                row = (await session.execute(stmt)).mappings().one()
                return _row_to_complaint(row)
        except (ServiceUnavailableError, NotFoundError, ConflictError):
            raise
        except IntegrityError as exc:
            orig_msg = str(getattr(exc, "orig", exc)).lower()
            if "fk_complaints_category_code" in orig_msg:
                raise ValidationAppError(
                    f"Unsupported grievance category '{category_code}'.",
                    code="invalid_category",
                ) from exc
            raise ValidationAppError(
                "Complaint reclassification violated database integrity constraints.",
                code="reclassification_integrity_error",
            ) from exc
        except (SQLAlchemyError, OSError, TimeoutError) as exc:
            _repo_logger.error(
                "Failed to reclassify complaint in PostgreSQL",
                extra={"context": {"error_type": type(exc).__name__}},
            )
            raise ServiceUnavailableError(
                "Database service is temporarily unavailable.",
                code="database_unavailable",
            ) from exc

    async def propose_resolution(
        self,
        *,
        complaint_id: str,
        resolution_summary: str,
        proposed_by: str,
        proposed_at: datetime,
    ) -> ComplaintRecord:
        """Persist an officer resolution proposal moving status to resolution_proposed."""
        ts = _to_utc(proposed_at)
        stmt = (
            update(complaints_table)
            .where(complaints_table.c.complaint_id == complaint_id)
            .values(
                resolution_summary=resolution_summary,
                resolution_proposed_by=proposed_by,
                resolution_proposed_at=ts,
                status=ComplaintStatus.RESOLUTION_PROPOSED.value,
                updated_at=ts,
                version=complaints_table.c.version + 1,
            )
            .returning(*complaints_table.c)
        )
        return await self._execute_single_update(stmt, complaint_id=complaint_id)

    async def confirm_resolution(
        self,
        *,
        complaint_id: str,
        new_status: ComplaintStatus,
        confirmed_at: datetime,
    ) -> ComplaintRecord:
        """Persist citizen/authorized resolution confirmation timestamp and status."""
        ts = _to_utc(confirmed_at)
        stmt = (
            update(complaints_table)
            .where(complaints_table.c.complaint_id == complaint_id)
            .values(
                status=new_status.value,
                citizen_resolution_confirmed_at=ts,
                updated_at=ts,
                version=complaints_table.c.version + 1,
            )
            .returning(*complaints_table.c)
        )
        return await self._execute_single_update(stmt, complaint_id=complaint_id)

    async def dispute_resolution(
        self,
        *,
        complaint_id: str,
        reason: str,
        disputed_at: datetime,
    ) -> ComplaintRecord:
        """Reopen complaint and increment dispute counters atomically."""
        ts = _to_utc(disputed_at)
        stmt = (
            update(complaints_table)
            .where(complaints_table.c.complaint_id == complaint_id)
            .values(
                status=ComplaintStatus.REOPENED.value,
                dispute_count=complaints_table.c.dispute_count + 1,
                last_disputed_at=ts,
                last_dispute_reason=reason,
                updated_at=ts,
                version=complaints_table.c.version + 1,
            )
            .returning(*complaints_table.c)
        )
        return await self._execute_single_update(stmt, complaint_id=complaint_id)

    async def update_sentiment(
        self,
        *,
        complaint_id: str,
        sentiment_label: SentimentLabel,
        sentiment_confidence: float,
        sentiment_provider: str,
        analyzed_at: datetime,
    ) -> ComplaintRecord:
        """Persist non-authoritative sentiment metadata on the complaint row."""
        ts = _to_utc(analyzed_at)
        stmt = (
            update(complaints_table)
            .where(complaints_table.c.complaint_id == complaint_id)
            .values(
                sentiment_label=sentiment_label.value,
                sentiment_confidence=sentiment_confidence,
                sentiment_provider=sentiment_provider,
                sentiment_analyzed_at=ts,
            )
            .returning(*complaints_table.c)
        )
        return await self._execute_single_update(stmt, complaint_id=complaint_id)

    async def _execute_single_update(self, stmt: Any, *, complaint_id: str) -> ComplaintRecord:
        try:
            async with self._db.session_scope() as (session, _):
                row = (await session.execute(stmt)).mappings().one_or_none()
                if row is None:
                    raise NotFoundError(f"Complaint '{complaint_id}' was not found.")
                return _row_to_complaint(row)
        except (ServiceUnavailableError, NotFoundError):
            raise
        except (SQLAlchemyError, OSError, TimeoutError) as exc:
            _repo_logger.error(
                "Failed to update complaint lifecycle fields in PostgreSQL",
                extra={"context": {"error_type": type(exc).__name__}},
            )
            raise ServiceUnavailableError(
                "Database service is temporarily unavailable.",
                code="database_unavailable",
            ) from exc


class PostgreSQLAuditSink:
    """Append-only PostgreSQL AuditSink preserving AI_SYSTEM invariants and sanitization."""

    def __init__(self, db_manager: DatabaseManager) -> None:
        self._db = db_manager

    async def record(self, entry: AuditEntry) -> None:
        """Persist a validated, sanitized audit entry."""
        sanitized_meta = _sanitize_audit_metadata(entry.metadata)
        entity_type = "complaint" if entry.complaint_id is not None else "system"
        stmt = audit_logs_table.insert().values(
            id=entry.audit_id,
            actor_type=entry.actor_type.value,
            actor_id=entry.actor_id,
            action=entry.action,
            entity_type=entity_type,
            entity_id=entry.complaint_id,
            component_id=entry.component_id,
            reason=entry.reason,
            confidence=entry.confidence,
            request_id=entry.request_id,
            metadata=sanitized_meta,
            created_at=entry.timestamp,
        )
        try:
            async with self._db.session_scope() as (session, _), session.begin_nested():
                await session.execute(stmt)
        except IntegrityError as exc:
            raise ValidationAppError(
                "Audit record violated database integrity constraints.",
                code="audit_integrity_error",
            ) from exc
        except ServiceUnavailableError:
            raise
        except (SQLAlchemyError, OSError, TimeoutError) as exc:
            _repo_logger.error(
                "Failed to record audit entry in PostgreSQL",
                extra={"context": {"error_type": type(exc).__name__}},
            )
            raise ServiceUnavailableError(
                "Database service is temporarily unavailable.",
                code="database_unavailable",
            ) from exc

    async def list_entries(self, *, complaint_id: str | None = None) -> tuple[AuditEntry, ...]:
        """Retrieve stored audit entries in chronological order."""
        stmt = select(audit_logs_table).order_by(
            audit_logs_table.c.created_at.asc(),
            audit_logs_table.c.id.asc(),
        )
        if complaint_id is not None:
            stmt = stmt.where(
                and_(
                    audit_logs_table.c.entity_type == "complaint",
                    audit_logs_table.c.entity_id == complaint_id,
                )
            )
        try:
            async with self._db.session_scope() as (session, _):
                rows = (await session.execute(stmt)).mappings().all()
                return tuple(_row_to_audit_entry(row) for row in rows)
        except ServiceUnavailableError:
            raise
        except (SQLAlchemyError, OSError, TimeoutError) as exc:
            _repo_logger.error(
                "Failed to query audit entries from PostgreSQL",
                extra={"context": {"error_type": type(exc).__name__}},
            )
            raise ServiceUnavailableError(
                "Database service is temporarily unavailable.",
                code="database_unavailable",
            ) from exc


class PostgreSQLConversationStore:
    """Durable PostgreSQL ConversationStore with advisory locking and session isolation."""

    def __init__(
        self,
        db_manager: DatabaseManager,
        *,
        channel: Channel = Channel.TELEGRAM,
        ttl_seconds: int = 1800,
    ) -> None:
        self._db = db_manager
        self._channel = channel
        self._ttl_seconds = ttl_seconds
        self._local_locks: dict[str, asyncio.Lock] = {}
        self._locks_guard = asyncio.Lock()

    async def get(self, user_key: str) -> ConversationSession | None:
        """Fetch persisted conversation session isolated by (channel, channel_user_key)."""
        stmt = select(conversation_sessions_table).where(
            and_(
                conversation_sessions_table.c.channel == self._channel.value,
                conversation_sessions_table.c.channel_user_key == user_key,
            )
        )
        try:
            async with self._db.session_scope() as (session, _):
                row = (await session.execute(stmt)).mappings().one_or_none()
                return _row_to_session(row) if row is not None else None
        except ServiceUnavailableError:
            raise
        except (SQLAlchemyError, OSError, TimeoutError) as exc:
            _repo_logger.error(
                "Failed to load conversation session from PostgreSQL",
                extra={"context": {"error_type": type(exc).__name__}},
            )
            raise ServiceUnavailableError(
                "Database service is temporarily unavailable.",
                code="database_unavailable",
            ) from exc

    async def save(self, session_model: ConversationSession) -> None:
        """Upsert conversation session atomically into PostgreSQL."""
        expires_at = (
            session_model.updated_at + timedelta(seconds=self._ttl_seconds)
            if session_model.state in ACTIVE_DRAFT_STATES
            else None
        )
        draft_payload = {
            "intake_mode": session_model.intake_mode,
            "description": session_model.description,
            "original_message": session_model.original_message,
            "ai_summary": session_model.ai_summary,
            "ai_decision_id": session_model.ai_decision_id,
            "ai_requires_human_review": session_model.ai_requires_human_review,
            "ai_identity_hiding": session_model.ai_identity_hiding,
            "missing_fields": list(session_model.missing_fields),
            "pending_clarification_field": session_model.pending_clarification_field,
            "clarification_count": session_model.clarification_count,
            "reported_duration": session_model.reported_duration,
            "category_code": session_model.category_code,
            "category_label": session_model.category_label,
            "location": session_model.location,
            "urgency": session_model.urgency.value if session_model.urgency else None,
            "completed_complaint_id": session_model.completed_complaint_id,
            "return_to_confirmation": session_model.return_to_confirmation,
        }
        selected_language = session_model.language.value if session_model.language else None

        insert_stmt = pg_insert(conversation_sessions_table).values(
            id=uuid4(),
            channel=self._channel.value,
            channel_user_key=session_model.user_key,
            current_state=session_model.state.value,
            selected_language=selected_language,
            draft_payload=draft_payload,
            submission_idempotency_key=session_model.submission_idempotency_key,
            created_at=session_model.created_at,
            updated_at=session_model.updated_at,
            expires_at=expires_at,
        )
        upsert_stmt = insert_stmt.on_conflict_do_update(
            constraint="uq_conversation_sessions_channel_user",
            set_={
                "current_state": insert_stmt.excluded.current_state,
                "selected_language": insert_stmt.excluded.selected_language,
                "draft_payload": insert_stmt.excluded.draft_payload,
                "submission_idempotency_key": insert_stmt.excluded.submission_idempotency_key,
                "updated_at": insert_stmt.excluded.updated_at,
                "expires_at": insert_stmt.excluded.expires_at,
            },
        )
        try:
            async with self._db.session_scope() as (db_session, _):
                await db_session.execute(upsert_stmt)
        except ServiceUnavailableError:
            raise
        except (SQLAlchemyError, OSError, TimeoutError) as exc:
            _repo_logger.error(
                "Failed to persist conversation session to PostgreSQL",
                extra={"context": {"error_type": type(exc).__name__}},
            )
            raise ServiceUnavailableError(
                "Database service is temporarily unavailable.",
                code="database_unavailable",
            ) from exc

    async def delete(self, user_key: str) -> None:
        """Delete stored conversation session for (channel, user_key)."""
        stmt = delete(conversation_sessions_table).where(
            and_(
                conversation_sessions_table.c.channel == self._channel.value,
                conversation_sessions_table.c.channel_user_key == user_key,
            )
        )
        try:
            async with self._db.session_scope() as (db_session, _):
                await db_session.execute(stmt)
        except ServiceUnavailableError:
            raise
        except (SQLAlchemyError, OSError, TimeoutError) as exc:
            _repo_logger.error(
                "Failed to delete conversation session from PostgreSQL",
                extra={"context": {"error_type": type(exc).__name__}},
            )
            raise ServiceUnavailableError(
                "Database service is temporarily unavailable.",
                code="database_unavailable",
            ) from exc

    @asynccontextmanager
    async def user_lock(self, user_key: str) -> AsyncIterator[None]:
        """Serialize intra-process and cross-process updates for one platform user."""
        async with self._locks_guard:
            local_lock = self._local_locks.setdefault(user_key, asyncio.Lock())
        lock_key = _advisory_lock_key(self._channel, user_key)
        async with local_lock, self._db.advisory_lock(lock_key):
            yield
