"""Temporary in-memory complaint and category repositories for isolated unit tests.

NOTE: These implementations store records only in process memory and are intended
for isolated unit testing or explicit non-production development without a database.
"""

from __future__ import annotations

import asyncio
from collections.abc import Sequence
from datetime import UTC, datetime

from app.core.errors import ConflictError, NotFoundError, ValidationAppError
from app.models.complaint import (
    TEMPORARY_CATEGORY_CATALOGUE,
    CategoryOption,
    ComplaintRecord,
)
from app.models.enums import Channel, ComplaintStatus, RoutingStatus, SentimentLabel


class InMemoryCategoryRepository:
    """In-memory CategoryRepository backed by the temporary category catalogue."""

    def __init__(
        self,
        categories: Sequence[CategoryOption] = TEMPORARY_CATEGORY_CATALOGUE,
    ) -> None:
        self._categories = tuple(categories)
        self._by_code = {item.code: item for item in self._categories}

    async def list_categories(self) -> tuple[CategoryOption, ...]:
        """Return configured categories in order."""
        return self._categories

    async def get_by_code(self, code: str) -> CategoryOption | None:
        """Return category matching normalized code, or None."""
        return self._by_code.get(code.strip().lower())


class InMemoryComplaintRepository:
    """Concurrency-safe in-memory ComplaintRepository implementation."""

    def __init__(self) -> None:
        self._by_id: dict[str, ComplaintRecord] = {}
        self._idempotency_index: dict[tuple[Channel, str, str], str] = {}
        self._lock = asyncio.Lock()

    async def create(self, record: ComplaintRecord) -> ComplaintRecord:
        """Atomically store a complaint or return the existing record for matching key."""
        async with self._lock:
            if record.idempotency_key is not None:
                idem_tuple = (
                    record.originating_channel,
                    record.channel_user_ref,
                    record.idempotency_key,
                )
                existing_id = self._idempotency_index.get(idem_tuple)
                if existing_id is not None:
                    return self._by_id[existing_id]

            if record.complaint_id in self._by_id:
                raise ConflictError(
                    f"Complaint ID '{record.complaint_id}' already exists.",
                    code="duplicate_complaint_id",
                )

            self._by_id[record.complaint_id] = record
            if record.idempotency_key is not None:
                self._idempotency_index[
                    (
                        record.originating_channel,
                        record.channel_user_ref,
                        record.idempotency_key,
                    )
                ] = record.complaint_id
            return record

    async def get_by_id(self, complaint_id: str) -> ComplaintRecord | None:
        """Return a complaint by ID, or None if absent."""
        async with self._lock:
            return self._by_id.get(complaint_id)

    async def get_by_idempotency_key(
        self,
        *,
        originating_channel: Channel,
        channel_user_ref: str,
        idempotency_key: str,
    ) -> ComplaintRecord | None:
        """Return existing complaint for an idempotency key, or None."""
        async with self._lock:
            existing_id = self._idempotency_index.get(
                (originating_channel, channel_user_ref, idempotency_key)
            )
            if existing_id is None:
                return None
            return self._by_id.get(existing_id)

    async def list_by_channel_user(
        self,
        *,
        originating_channel: Channel,
        channel_user_ref: str,
        limit: int = 50,
        offset: int = 0,
    ) -> tuple[ComplaintRecord, ...]:
        """List complaints owned by (originating_channel, channel_user_ref), newest first."""
        if limit < 1 or offset < 0:
            raise ValidationAppError("Pagination bounds must satisfy limit >= 1 and offset >= 0.")
        async with self._lock:
            matches = [
                record
                for record in self._by_id.values()
                if record.originating_channel == originating_channel
                and record.channel_user_ref == channel_user_ref
            ]
        matches.sort(key=lambda item: item.created_at, reverse=True)
        return tuple(matches[offset : offset + limit])

    async def update_status(
        self,
        *,
        complaint_id: str,
        new_status: ComplaintStatus,
        updated_at: datetime,
    ) -> ComplaintRecord:
        """Update status on an existing complaint record."""
        if updated_at.tzinfo is None:
            raise ValidationAppError("updated_at timestamp must be timezone-aware.")
        async with self._lock:
            existing = self._by_id.get(complaint_id)
            if existing is None:
                raise NotFoundError(f"Complaint '{complaint_id}' was not found.")
            updated = existing.model_copy(
                update={
                    "status": new_status,
                    "updated_at": updated_at.astimezone(UTC),
                    "version": existing.version + 1,
                }
            )
            self._by_id[complaint_id] = updated
            return updated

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
        """Filter stored complaints newest first for staff dashboard operations."""
        if limit < 1 or offset < 0:
            raise ValidationAppError("Pagination bounds must satisfy limit >= 1 and offset >= 0.")
        needle = search.strip().lower() if search and search.strip() else None
        cat = category_code.strip().lower() if category_code and category_code.strip() else None
        dept = (
            assigned_department_code.strip().lower()
            if assigned_department_code and assigned_department_code.strip()
            else None
        )
        officer = (
            assigned_officer_id.strip()
            if assigned_officer_id and assigned_officer_id.strip()
            else None
        )
        async with self._lock:
            records = list(self._by_id.values())
        filtered: list[ComplaintRecord] = []
        for rec in records:
            if cat is not None and rec.category_code.lower() != cat:
                continue
            if dept is not None and (rec.assigned_department_code or "").lower() != dept:
                continue
            if officer is not None and (rec.assigned_officer_id or "") != officer:
                continue
            if routing_status is not None and rec.routing_status != routing_status:
                continue
            if status is not None and rec.status != status:
                continue
            if originating_channel is not None and rec.originating_channel != originating_channel:
                continue
            if created_after is not None and rec.created_at < created_after.astimezone(UTC):
                continue
            if created_before is not None and rec.created_at > created_before.astimezone(UTC):
                continue
            if needle is not None:
                haystack = " ".join(
                    (
                        rec.complaint_id.lower(),
                        rec.description.lower(),
                        rec.location.lower(),
                        rec.category_label.lower(),
                    )
                )
                if needle not in haystack:
                    continue
            filtered.append(rec)
        filtered.sort(key=lambda item: item.created_at, reverse=True)
        return tuple(filtered[offset : offset + limit])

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
        """Assign department/officer and advance status atomically."""
        ts = assigned_at.astimezone(UTC)
        resolved_routing = routing_status or (
            RoutingStatus.ASSIGNED
            if department_code is not None and officer_id is not None
            else (
                RoutingStatus.AWAITING_OFFICER
                if department_code is not None
                else RoutingStatus.PENDING_ROUTING
            )
        )
        async with self._lock:
            existing = self._by_id.get(complaint_id)
            if existing is None:
                raise NotFoundError(f"Complaint '{complaint_id}' was not found.")
            if expected_version is not None and existing.version != expected_version:
                raise ConflictError(
                    "Complaint was modified concurrently; please reload and retry.",
                    code="concurrent_modification",
                )
            updated = existing.model_copy(
                update={
                    "assigned_department_code": department_code,
                    "assigned_officer_id": officer_id,
                    "assigned_at": ts
                    if (department_code is not None or officer_id is not None)
                    else None,
                    "status": new_status,
                    "routing_status": resolved_routing,
                    "routing_failure_reason": routing_failure_reason,
                    "updated_at": ts,
                    "version": existing.version + 1,
                }
            )
            self._by_id[complaint_id] = updated
            return updated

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
        """Atomically update complaint category and resulting department/officer assignment."""
        ts = reclassified_at.astimezone(UTC)
        async with self._lock:
            existing = self._by_id.get(complaint_id)
            if existing is None:
                raise NotFoundError(f"Complaint '{complaint_id}' was not found.")
            if expected_version is not None and existing.version != expected_version:
                raise ConflictError(
                    "Complaint was modified concurrently; please reload and retry.",
                    code="concurrent_modification",
                )
            updated = existing.model_copy(
                update={
                    "category_code": category_code,
                    "category_label": category_label,
                    "assigned_department_code": department_code,
                    "assigned_officer_id": officer_id,
                    "assigned_at": ts
                    if (department_code is not None or officer_id is not None)
                    else None,
                    "status": new_status,
                    "routing_status": routing_status,
                    "routing_failure_reason": routing_failure_reason,
                    "updated_at": ts,
                    "version": existing.version + 1,
                }
            )
            self._by_id[complaint_id] = updated
            return updated

    async def propose_resolution(
        self,
        *,
        complaint_id: str,
        resolution_summary: str,
        proposed_by: str,
        proposed_at: datetime,
    ) -> ComplaintRecord:
        """Record officer resolution proposal awaiting citizen confirm or dispute."""
        ts = proposed_at.astimezone(UTC)
        async with self._lock:
            existing = self._by_id.get(complaint_id)
            if existing is None:
                raise NotFoundError(f"Complaint '{complaint_id}' was not found.")
            updated = existing.model_copy(
                update={
                    "resolution_summary": resolution_summary,
                    "resolution_proposed_by": proposed_by,
                    "resolution_proposed_at": ts,
                    "status": ComplaintStatus.RESOLUTION_PROPOSED,
                    "updated_at": ts,
                    "version": existing.version + 1,
                }
            )
            self._by_id[complaint_id] = updated
            return updated

    async def confirm_resolution(
        self,
        *,
        complaint_id: str,
        new_status: ComplaintStatus,
        confirmed_at: datetime,
    ) -> ComplaintRecord:
        """Record citizen/authorized confirmation of resolution."""
        ts = confirmed_at.astimezone(UTC)
        async with self._lock:
            existing = self._by_id.get(complaint_id)
            if existing is None:
                raise NotFoundError(f"Complaint '{complaint_id}' was not found.")
            updated = existing.model_copy(
                update={
                    "status": new_status,
                    "citizen_resolution_confirmed_at": ts,
                    "updated_at": ts,
                    "version": existing.version + 1,
                }
            )
            self._by_id[complaint_id] = updated
            return updated

    async def dispute_resolution(
        self,
        *,
        complaint_id: str,
        reason: str,
        disputed_at: datetime,
    ) -> ComplaintRecord:
        """Reopen complaint and increment dispute count."""
        ts = disputed_at.astimezone(UTC)
        async with self._lock:
            existing = self._by_id.get(complaint_id)
            if existing is None:
                raise NotFoundError(f"Complaint '{complaint_id}' was not found.")
            updated = existing.model_copy(
                update={
                    "status": ComplaintStatus.REOPENED,
                    "dispute_count": existing.dispute_count + 1,
                    "last_disputed_at": ts,
                    "last_dispute_reason": reason,
                    "updated_at": ts,
                    "version": existing.version + 1,
                }
            )
            self._by_id[complaint_id] = updated
            return updated

    async def update_sentiment(
        self,
        *,
        complaint_id: str,
        sentiment_label: SentimentLabel,
        sentiment_confidence: float,
        sentiment_provider: str,
        analyzed_at: datetime,
    ) -> ComplaintRecord:
        """Persist non-authoritative sentiment metadata on the complaint record."""
        ts = analyzed_at.astimezone(UTC)
        async with self._lock:
            existing = self._by_id.get(complaint_id)
            if existing is None:
                raise NotFoundError(f"Complaint '{complaint_id}' was not found.")
            updated = existing.model_copy(
                update={
                    "sentiment_label": sentiment_label,
                    "sentiment_confidence": sentiment_confidence,
                    "sentiment_provider": sentiment_provider,
                    "sentiment_analyzed_at": ts,
                }
            )
            self._by_id[complaint_id] = updated
            return updated
