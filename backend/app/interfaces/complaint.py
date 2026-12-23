"""Persistence protocols for channel-agnostic grievance records and categories."""

from __future__ import annotations

from collections.abc import Sequence
from datetime import datetime
from typing import Protocol

from app.models.complaint import CategoryOption, ComplaintRecord
from app.models.enums import Channel, ComplaintStatus, RoutingStatus, SentimentLabel


class CategoryRepository(Protocol):
    """Protocol abstracting retrieval of active grievance categories."""

    async def list_categories(self) -> Sequence[CategoryOption]:
        """Return active grievance categories in display order."""
        ...

    async def get_by_code(self, code: str) -> CategoryOption | None:
        """Fetch an active category by normalized code, or None."""
        ...


class ComplaintRepository(Protocol):
    """Protocol abstracting complaint persistence away from services and channels."""

    async def create(self, record: ComplaintRecord) -> ComplaintRecord:
        """Persist a new complaint record, enforcing idempotency if key matches."""
        ...

    async def get_by_id(self, complaint_id: str) -> ComplaintRecord | None:
        """Fetch a single complaint record by its canonical ID."""
        ...

    async def get_by_idempotency_key(
        self,
        *,
        originating_channel: Channel,
        channel_user_ref: str,
        idempotency_key: str,
    ) -> ComplaintRecord | None:
        """Return an existing complaint matching the submitter idempotency key, if any."""
        ...

    async def list_by_channel_user(
        self,
        *,
        originating_channel: Channel,
        channel_user_ref: str,
        limit: int = 50,
        offset: int = 0,
    ) -> Sequence[ComplaintRecord]:
        """List complaints submitted by the exact (channel, user_ref) identity."""
        ...

    async def update_status(
        self,
        *,
        complaint_id: str,
        new_status: ComplaintStatus,
        updated_at: datetime,
    ) -> ComplaintRecord:
        """Update complaint status and updated_at timestamp, raising NotFoundError if absent."""
        ...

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
    ) -> Sequence[ComplaintRecord]:
        """List staff-accessible complaints with optional operational filters."""
        ...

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
        """Persist assignment metadata and status update atomically."""
        ...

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
        """Persist category reclassification alongside resulting routing/assignment fields."""
        ...

    async def propose_resolution(
        self,
        *,
        complaint_id: str,
        resolution_summary: str,
        proposed_by: str,
        proposed_at: datetime,
    ) -> ComplaintRecord:
        """Record an officer resolution proposal moving status to resolution_proposed."""
        ...

    async def confirm_resolution(
        self,
        *,
        complaint_id: str,
        new_status: ComplaintStatus,
        confirmed_at: datetime,
    ) -> ComplaintRecord:
        """Persist citizen/authorized resolution confirmation timestamp and resulting status."""
        ...

    async def dispute_resolution(
        self,
        *,
        complaint_id: str,
        reason: str,
        disputed_at: datetime,
    ) -> ComplaintRecord:
        """Reopen a complaint and increment dispute counters when resolution is disputed."""
        ...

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
        ...
