"""Persistence protocol for department officer directories, workloads, and assignment logs."""

from __future__ import annotations

from collections.abc import Sequence
from datetime import datetime
from typing import Protocol

from app.models.assignment import (
    ComplaintAssignmentRecord,
    DepartmentOfficerRecord,
    DepartmentWorkloadSummary,
    OfficerWorkloadSummary,
)


class AssignmentRepository(Protocol):
    """Protocol abstracting officer directory, workload aggregation, and assignment history."""

    async def upsert_officers(
        self,
        officers: Sequence[DepartmentOfficerRecord],
    ) -> tuple[DepartmentOfficerRecord, ...]:
        """Idempotently create or update department officer directory records."""
        ...

    async def get_officer(self, officer_id: str) -> DepartmentOfficerRecord | None:
        """Fetch an officer record by canonical officer_id, or None."""
        ...

    async def list_officers(
        self,
        *,
        department_code: str | None = None,
        include_inactive: bool = False,
        available_only: bool = False,
    ) -> tuple[DepartmentOfficerRecord, ...]:
        """List officer records ordered by officer_id."""
        ...

    async def lock_officer(self, officer_id: str) -> DepartmentOfficerRecord | None:
        """Acquire a row lock on the officer record within an active transaction."""
        ...

    async def get_officer_workloads(
        self,
        *,
        department_code: str | None = None,
        include_inactive: bool = False,
        now: datetime | None = None,
    ) -> tuple[OfficerWorkloadSummary, ...]:
        """Compute active/pending/overdue/urgent workload counts per officer."""
        ...

    async def get_department_workloads(
        self,
        *,
        department_code: str | None = None,
        now: datetime | None = None,
    ) -> tuple[DepartmentWorkloadSummary, ...]:
        """Compute department-wide queue, officer availability, capacity, and imbalance metrics."""
        ...

    async def record_assignment(
        self,
        record: ComplaintAssignmentRecord,
    ) -> ComplaintAssignmentRecord:
        """Append an immutable assignment history entry idempotently."""
        ...

    async def list_assignments_for_complaint(
        self,
        complaint_id: str,
    ) -> tuple[ComplaintAssignmentRecord, ...]:
        """List immutable assignment history entries for one complaint ordered oldest first."""
        ...
