"""In-memory and PostgreSQL repositories for officer directory, workloads, and assignments."""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Sequence
from datetime import UTC, datetime, timedelta
from typing import Any

from sqlalchemy import and_, asc, case, func, literal, select
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.engine import RowMapping
from sqlalchemy.exc import IntegrityError, SQLAlchemyError

from app.core.errors import NotFoundError, ServiceUnavailableError, ValidationAppError
from app.core.logging import APP_LOGGER_NAME
from app.database.engine import DatabaseManager
from app.database.tables import (
    complaint_assignments_table,
    complaints_table,
    department_officers_table,
    departments_table,
    grievance_categories_table,
)
from app.infrastructure.complaint_repository import InMemoryComplaintRepository
from app.infrastructure.master_data_repository import InMemoryMasterDataRepository
from app.models.assignment import (
    ComplaintAssignmentRecord,
    DepartmentOfficerRecord,
    DepartmentWorkloadSummary,
    OfficerWorkloadSummary,
)
from app.models.enums import (
    ActorType,
    AssignmentSource,
    ComplaintStatus,
    RoutingStatus,
    UrgencyLevel,
)

_logger = logging.getLogger(f"{APP_LOGGER_NAME}.assignment_repo")

UNRESOLVED_STATUS_VALUES: tuple[str, ...] = (
    ComplaintStatus.AWAITING_REVIEW.value,
    ComplaintStatus.UNDER_REVIEW.value,
    ComplaintStatus.CLARIFICATION_REQUESTED.value,
    ComplaintStatus.RESOLUTION_PROPOSED.value,
    ComplaintStatus.REOPENED.value,
)
UNRESOLVED_STATUS_SET: frozenset[ComplaintStatus] = frozenset(
    {
        ComplaintStatus.AWAITING_REVIEW,
        ComplaintStatus.UNDER_REVIEW,
        ComplaintStatus.CLARIFICATION_REQUESTED,
        ComplaintStatus.RESOLUTION_PROPOSED,
        ComplaintStatus.REOPENED,
    }
)
DEFAULT_SLA_DAYS = 3


def _to_utc(dt: datetime) -> datetime:
    if dt.tzinfo is None:
        return dt.replace(tzinfo=UTC)
    return dt.astimezone(UTC)


def _compute_imbalance(workloads: Sequence[OfficerWorkloadSummary], awaiting_officer: int) -> bool:
    if awaiting_officer > 0:
        return True
    available = [item for item in workloads if item.officer.is_active and item.officer.is_available]
    if len(available) < 2:
        return False
    counts = [item.active_complaint_count for item in available]
    ratios = [item.utilization_ratio for item in available]
    return (max(counts) - min(counts)) >= 3 or (max(ratios) - min(ratios)) >= 0.4


def _row_to_officer(row: RowMapping) -> DepartmentOfficerRecord:
    raw_specs = row.get("category_specializations") or ()
    return DepartmentOfficerRecord(
        id=row["id"],
        officer_id=str(row["officer_id"]),
        display_name=str(row["display_name"]),
        department_code=str(row["department_code"]),
        jurisdiction=str(row["jurisdiction"]) if row.get("jurisdiction") is not None else None,
        taluka=str(row["taluka"]) if row.get("taluka") is not None else None,
        category_specializations=tuple(str(item) for item in raw_specs),
        is_supervisor=bool(row["is_supervisor"]),
        is_active=bool(row["is_active"]),
        is_available=bool(row["is_available"]),
        max_active_workload=int(row["max_active_workload"]),
        source_version=str(row["source_version"]),
        created_at=_to_utc(row["created_at"]),
        updated_at=_to_utc(row["updated_at"]),
    )


def _row_to_assignment(row: RowMapping) -> ComplaintAssignmentRecord:
    return ComplaintAssignmentRecord(
        assignment_id=row["assignment_id"],
        complaint_id=str(row["complaint_id"]),
        previous_department_code=(
            str(row["previous_department_code"])
            if row.get("previous_department_code") is not None
            else None
        ),
        new_department_code=(
            str(row["new_department_code"]) if row.get("new_department_code") is not None else None
        ),
        previous_officer_id=(
            str(row["previous_officer_id"]) if row.get("previous_officer_id") is not None else None
        ),
        new_officer_id=(
            str(row["new_officer_id"]) if row.get("new_officer_id") is not None else None
        ),
        assignment_source=AssignmentSource(str(row["assignment_source"])),
        routing_status=RoutingStatus(str(row["routing_status"])),
        reason=str(row["reason"]),
        internal_remark=(
            str(row["internal_remark"]) if row.get("internal_remark") is not None else None
        ),
        actor_type=ActorType(str(row["actor_type"])),
        actor_id=str(row["actor_id"]),
        policy_decision_id=row.get("policy_decision_id"),
        idempotency_key=(
            str(row["idempotency_key"]) if row.get("idempotency_key") is not None else None
        ),
        metadata=dict(row.get("metadata") or {}),
        created_at=_to_utc(row["created_at"]),
    )


class InMemoryAssignmentRepository:
    """Thread/async-safe in-memory AssignmentRepository for isolated unit tests."""

    def __init__(
        self,
        *,
        complaint_repo: InMemoryComplaintRepository,
        master_data_repo: InMemoryMasterDataRepository,
    ) -> None:
        self._complaints = complaint_repo
        self._master_data = master_data_repo
        self._officers: dict[str, DepartmentOfficerRecord] = {}
        self._assignments: list[ComplaintAssignmentRecord] = []
        self._assignment_idem: dict[str, ComplaintAssignmentRecord] = {}
        self._lock = asyncio.Lock()

    async def upsert_officers(
        self,
        officers: Sequence[DepartmentOfficerRecord],
    ) -> tuple[DepartmentOfficerRecord, ...]:
        """Upsert officers in memory validating referenced departments exist."""
        results: list[DepartmentOfficerRecord] = []
        for officer in officers:
            dept = await self._master_data.get_department(officer.department_code)
            if dept is None:
                raise ValidationAppError(
                    f"Unknown department '{officer.department_code}' "
                    f"for officer '{officer.officer_id}'.",
                    code="unknown_department_reference",
                )
        async with self._lock:
            for officer in officers:
                existing = self._officers.get(officer.officer_id)
                stored = officer.model_copy(
                    update={
                        "id": existing.id if existing is not None else officer.id,
                        "created_at": existing.created_at
                        if existing is not None
                        else officer.created_at,
                    }
                )
                self._officers[stored.officer_id] = stored
                results.append(stored)
        return tuple(results)

    async def get_officer(self, officer_id: str) -> DepartmentOfficerRecord | None:
        """Fetch an officer record by ID."""
        cleaned = officer_id.strip()
        if not cleaned:
            return None
        async with self._lock:
            return self._officers.get(cleaned)

    async def list_officers(
        self,
        *,
        department_code: str | None = None,
        include_inactive: bool = False,
        available_only: bool = False,
    ) -> tuple[DepartmentOfficerRecord, ...]:
        """List officers matching optional department, active, and availability filters."""
        dept_filter = (
            department_code.strip().lower() if department_code and department_code.strip() else None
        )
        async with self._lock:
            officers = list(self._officers.values())
        filtered = [
            item
            for item in officers
            if (dept_filter is None or item.department_code == dept_filter)
            and (include_inactive or item.is_active)
            and (not available_only or item.is_available)
        ]
        filtered.sort(key=lambda item: item.officer_id)
        return tuple(filtered)

    async def lock_officer(self, officer_id: str) -> DepartmentOfficerRecord | None:
        """Return the current officer record under in-memory lock."""
        return await self.get_officer(officer_id)

    async def _sla_days_map(self) -> dict[str, int]:
        rules = await self._master_data.list_grievance_categories(
            active_only=True, limit=500, offset=0
        )
        sla_map: dict[str, int] = {}
        for rule in rules:
            existing = sla_map.get(rule.category_code)
            if existing is None or rule.default_sla_days < existing:
                sla_map[rule.category_code] = rule.default_sla_days
        return sla_map

    async def get_officer_workloads(
        self,
        *,
        department_code: str | None = None,
        include_inactive: bool = False,
        now: datetime | None = None,
    ) -> tuple[OfficerWorkloadSummary, ...]:
        """Compute live officer workload summaries from unresolved complaints."""
        ref_now = _to_utc(now or datetime.now(UTC))
        officers = await self.list_officers(
            department_code=department_code,
            include_inactive=include_inactive,
        )
        complaints = await self._complaints.list_filtered(
            assigned_department_code=department_code,
            limit=10000,
            offset=0,
        )
        sla_map = await self._sla_days_map()
        counts: dict[str, dict[str, int]] = {}
        for item in complaints:
            if item.status not in UNRESOLVED_STATUS_SET or not item.assigned_officer_id:
                continue
            bucket = counts.setdefault(
                item.assigned_officer_id,
                {"active": 0, "pending": 0, "overdue": 0, "urgent": 0},
            )
            bucket["active"] += 1
            if item.status in {
                ComplaintStatus.AWAITING_REVIEW,
                ComplaintStatus.CLARIFICATION_REQUESTED,
                ComplaintStatus.REOPENED,
            }:
                bucket["pending"] += 1
            sla_days = sla_map.get(item.category_code, DEFAULT_SLA_DAYS)
            if ref_now - item.created_at > timedelta(days=sla_days):
                bucket["overdue"] += 1
            if item.urgency == UrgencyLevel.URGENT:
                bucket["urgent"] += 1

        summaries: list[OfficerWorkloadSummary] = []
        for officer in officers:
            stats = counts.get(
                officer.officer_id, {"active": 0, "pending": 0, "overdue": 0, "urgent": 0}
            )
            active_count = stats["active"]
            ratio = round(active_count / max(officer.max_active_workload, 1), 4)
            summaries.append(
                OfficerWorkloadSummary(
                    officer=officer,
                    active_complaint_count=active_count,
                    pending_complaint_count=stats["pending"],
                    overdue_complaint_count=stats["overdue"],
                    urgent_complaint_count=stats["urgent"],
                    utilization_ratio=ratio,
                    is_at_capacity=active_count >= officer.max_active_workload,
                )
            )
        return tuple(summaries)

    async def get_department_workloads(
        self,
        *,
        department_code: str | None = None,
        now: datetime | None = None,
    ) -> tuple[DepartmentWorkloadSummary, ...]:
        """Compute department queue, officer capacity, and imbalance flags."""
        ref_now = _to_utc(now or datetime.now(UTC))
        dept_filter = (
            department_code.strip().lower() if department_code and department_code.strip() else None
        )
        departments = await self._master_data.list_departments(active_only=False)
        if dept_filter is not None:
            departments = tuple(item for item in departments if item.department_code == dept_filter)
        complaints = await self._complaints.list_filtered(
            assigned_department_code=dept_filter,
            limit=10000,
            offset=0,
        )
        sla_map = await self._sla_days_map()
        officer_workloads = await self.get_officer_workloads(
            department_code=dept_filter,
            include_inactive=True,
            now=ref_now,
        )
        by_dept_officers: dict[str, list[OfficerWorkloadSummary]] = {}
        for ow in officer_workloads:
            by_dept_officers.setdefault(ow.officer.department_code, []).append(ow)

        dept_stats: dict[str, dict[str, int]] = {}
        for item in complaints:
            if item.status not in UNRESOLVED_STATUS_SET or not item.assigned_department_code:
                continue
            bucket = dept_stats.setdefault(
                item.assigned_department_code,
                {"active": 0, "awaiting_officer": 0, "overdue": 0, "urgent": 0},
            )
            bucket["active"] += 1
            if (
                item.assigned_officer_id is None
                or item.routing_status == RoutingStatus.AWAITING_OFFICER
            ):
                bucket["awaiting_officer"] += 1
            sla_days = sla_map.get(item.category_code, DEFAULT_SLA_DAYS)
            if ref_now - item.created_at > timedelta(days=sla_days):
                bucket["overdue"] += 1
            if item.urgency == UrgencyLevel.URGENT:
                bucket["urgent"] += 1

        summaries: list[DepartmentWorkloadSummary] = []
        for dept in sorted(departments, key=lambda d: d.department_code):
            stats = dept_stats.get(
                dept.department_code,
                {"active": 0, "awaiting_officer": 0, "overdue": 0, "urgent": 0},
            )
            officers_here = by_dept_officers.get(dept.department_code, [])
            active_officers = [o for o in officers_here if o.officer.is_active]
            available_officers = [o for o in active_officers if o.officer.is_available]
            total_cap = sum(o.officer.max_active_workload for o in available_officers)
            avail_cap = sum(
                max(0, o.officer.max_active_workload - o.active_complaint_count)
                for o in available_officers
            )
            summaries.append(
                DepartmentWorkloadSummary(
                    department_code=dept.department_code,
                    department_name=dept.department_name,
                    is_active=dept.is_active,
                    total_active_complaints=stats["active"],
                    awaiting_officer_count=stats["awaiting_officer"],
                    overdue_count=stats["overdue"],
                    urgent_count=stats["urgent"],
                    active_officers_count=len(active_officers),
                    available_officers_count=len(available_officers),
                    total_capacity=total_cap,
                    available_capacity=avail_cap,
                    workload_imbalance_detected=_compute_imbalance(
                        available_officers,
                        stats["awaiting_officer"],
                    ),
                )
            )
        return tuple(summaries)

    async def record_assignment(
        self,
        record: ComplaintAssignmentRecord,
    ) -> ComplaintAssignmentRecord:
        """Append immutable assignment history entry idempotently."""
        async with self._lock:
            if record.idempotency_key is not None:
                existing = self._assignment_idem.get(record.idempotency_key)
                if existing is not None:
                    return existing
            self._assignments.append(record)
            if record.idempotency_key is not None:
                self._assignment_idem[record.idempotency_key] = record
            return record

    async def list_assignments_for_complaint(
        self,
        complaint_id: str,
    ) -> tuple[ComplaintAssignmentRecord, ...]:
        """List assignment history entries for a complaint ordered oldest first."""
        async with self._lock:
            matches = [item for item in self._assignments if item.complaint_id == complaint_id]
        matches.sort(key=lambda item: item.created_at)
        return tuple(matches)


class PostgreSQLAssignmentRepository:
    """PostgreSQL AssignmentRepository with row locks and single-query workloads."""

    def __init__(self, db_manager: DatabaseManager) -> None:
        self._db = db_manager

    async def upsert_officers(
        self,
        officers: Sequence[DepartmentOfficerRecord],
    ) -> tuple[DepartmentOfficerRecord, ...]:
        """Upsert officers atomically within one transaction."""
        if not officers:
            return ()
        stored: list[DepartmentOfficerRecord] = []
        try:
            async with self._db.session_scope() as (session, _):
                for officer in officers:
                    stmt = pg_insert(department_officers_table).values(
                        id=officer.id,
                        officer_id=officer.officer_id,
                        display_name=officer.display_name,
                        department_code=officer.department_code,
                        jurisdiction=officer.jurisdiction,
                        taluka=officer.taluka,
                        category_specializations=list(officer.category_specializations),
                        is_supervisor=officer.is_supervisor,
                        is_active=officer.is_active,
                        is_available=officer.is_available,
                        max_active_workload=officer.max_active_workload,
                        source_version=officer.source_version,
                        created_at=officer.created_at,
                        updated_at=officer.updated_at,
                    )
                    upsert_stmt = stmt.on_conflict_do_update(
                        constraint="uq_department_officers_officer_id",
                        set_={
                            "display_name": stmt.excluded.display_name,
                            "department_code": stmt.excluded.department_code,
                            "jurisdiction": stmt.excluded.jurisdiction,
                            "taluka": stmt.excluded.taluka,
                            "category_specializations": stmt.excluded.category_specializations,
                            "is_supervisor": stmt.excluded.is_supervisor,
                            "is_active": stmt.excluded.is_active,
                            "is_available": stmt.excluded.is_available,
                            "max_active_workload": stmt.excluded.max_active_workload,
                            "source_version": stmt.excluded.source_version,
                            "updated_at": stmt.excluded.updated_at,
                        },
                    ).returning(*department_officers_table.c)
                    row = (await session.execute(upsert_stmt)).mappings().one()
                    stored.append(_row_to_officer(row))
            return tuple(stored)
        except ServiceUnavailableError:
            raise
        except IntegrityError as exc:
            orig_msg = str(getattr(exc, "orig", exc)).lower()
            if "fk_dept_officers_department_code" in orig_msg:
                raise ValidationAppError(
                    "Officer references an unknown department code.",
                    code="unknown_department_reference",
                ) from exc
            raise ValidationAppError(
                "Officer directory entry violated database constraints.",
                code="officer_integrity_error",
            ) from exc
        except (SQLAlchemyError, OSError, TimeoutError) as exc:
            _logger.error(
                "Failed to upsert department officers in PostgreSQL",
                extra={"context": {"error_type": type(exc).__name__}},
            )
            raise ServiceUnavailableError(
                "Database service is temporarily unavailable.",
                code="database_unavailable",
            ) from exc

    async def get_officer(self, officer_id: str) -> DepartmentOfficerRecord | None:
        """Fetch an officer record by canonical officer_id."""
        cleaned = officer_id.strip()
        if not cleaned:
            return None
        stmt = select(department_officers_table).where(
            department_officers_table.c.officer_id == cleaned
        )
        try:
            async with self._db.session_scope() as (session, _):
                row = (await session.execute(stmt)).mappings().one_or_none()
                return _row_to_officer(row) if row is not None else None
        except ServiceUnavailableError:
            raise
        except (SQLAlchemyError, OSError, TimeoutError) as exc:
            _logger.error(
                "Failed to get officer from PostgreSQL",
                extra={"context": {"error_type": type(exc).__name__}},
            )
            raise ServiceUnavailableError(
                "Database service is temporarily unavailable.",
                code="database_unavailable",
            ) from exc

    async def list_officers(
        self,
        *,
        department_code: str | None = None,
        include_inactive: bool = False,
        available_only: bool = False,
    ) -> tuple[DepartmentOfficerRecord, ...]:
        """List officer directory rows ordered by officer_id."""
        conditions: list[Any] = []
        if department_code and department_code.strip():
            conditions.append(
                department_officers_table.c.department_code == department_code.strip().lower()
            )
        if not include_inactive:
            conditions.append(department_officers_table.c.is_active.is_(True))
        if available_only:
            conditions.append(department_officers_table.c.is_available.is_(True))
        stmt = select(department_officers_table)
        if conditions:
            stmt = stmt.where(and_(*conditions))
        stmt = stmt.order_by(asc(department_officers_table.c.officer_id))
        try:
            async with self._db.session_scope() as (session, _):
                rows = (await session.execute(stmt)).mappings().all()
                return tuple(_row_to_officer(row) for row in rows)
        except ServiceUnavailableError:
            raise
        except (SQLAlchemyError, OSError, TimeoutError) as exc:
            _logger.error(
                "Failed to list officers from PostgreSQL",
                extra={"context": {"error_type": type(exc).__name__}},
            )
            raise ServiceUnavailableError(
                "Database service is temporarily unavailable.",
                code="database_unavailable",
            ) from exc

    async def lock_officer(self, officer_id: str) -> DepartmentOfficerRecord | None:
        """Acquire SELECT ... FOR UPDATE lock on an officer row."""
        cleaned = officer_id.strip()
        if not cleaned:
            return None
        stmt = (
            select(department_officers_table)
            .where(department_officers_table.c.officer_id == cleaned)
            .with_for_update()
        )
        try:
            async with self._db.session_scope() as (session, _):
                row = (await session.execute(stmt)).mappings().one_or_none()
                return _row_to_officer(row) if row is not None else None
        except ServiceUnavailableError:
            raise
        except (SQLAlchemyError, OSError, TimeoutError) as exc:
            _logger.error(
                "Failed to lock officer row in PostgreSQL",
                extra={"context": {"error_type": type(exc).__name__}},
            )
            raise ServiceUnavailableError(
                "Database service is temporarily unavailable.",
                code="database_unavailable",
            ) from exc

    async def _fetch_complaint_counts_by_dept_and_officer(
        self,
        *,
        session: Any,
        department_code: str | None,
        ref_now: datetime,
    ) -> list[RowMapping]:
        sla_seconds_subq = (
            select(func.min(grievance_categories_table.c.default_sla_days) * 86400)
            .where(
                and_(
                    grievance_categories_table.c.category_code == complaints_table.c.category_code,
                    grievance_categories_table.c.is_active.is_(True),
                )
            )
            .correlate(complaints_table)
            .scalar_subquery()
        )
        sla_seconds_expr = func.coalesce(sla_seconds_subq, literal(DEFAULT_SLA_DAYS * 86400))
        is_overdue_expr = (
            func.extract("epoch", literal(ref_now) - complaints_table.c.created_at)
            > sla_seconds_expr
        )
        is_pending_expr = complaints_table.c.status.in_(
            (
                ComplaintStatus.AWAITING_REVIEW.value,
                ComplaintStatus.CLARIFICATION_REQUESTED.value,
                ComplaintStatus.REOPENED.value,
            )
        )
        is_awaiting_officer_expr = complaints_table.c.assigned_officer_id.is_(None) | (
            complaints_table.c.routing_status == RoutingStatus.AWAITING_OFFICER.value
        )
        is_urgent_expr = complaints_table.c.urgency == UrgencyLevel.URGENT.value

        conditions: list[Any] = [complaints_table.c.status.in_(UNRESOLVED_STATUS_VALUES)]
        if department_code and department_code.strip():
            conditions.append(
                complaints_table.c.assigned_department_code == department_code.strip().lower()
            )
        agg_stmt = (
            select(
                complaints_table.c.assigned_department_code.label("department_code"),
                complaints_table.c.assigned_officer_id.label("officer_id"),
                func.count().label("active_count"),
                func.coalesce(func.sum(case((is_pending_expr, 1), else_=0)), 0).label(
                    "pending_count"
                ),
                func.coalesce(func.sum(case((is_overdue_expr, 1), else_=0)), 0).label(
                    "overdue_count"
                ),
                func.coalesce(func.sum(case((is_urgent_expr, 1), else_=0)), 0).label(
                    "urgent_count"
                ),
                func.coalesce(func.sum(case((is_awaiting_officer_expr, 1), else_=0)), 0).label(
                    "awaiting_officer_count"
                ),
            )
            .where(and_(*conditions))
            .group_by(
                complaints_table.c.assigned_department_code,
                complaints_table.c.assigned_officer_id,
            )
        )
        return list((await session.execute(agg_stmt)).mappings().all())

    async def get_officer_workloads(
        self,
        *,
        department_code: str | None = None,
        include_inactive: bool = False,
        now: datetime | None = None,
    ) -> tuple[OfficerWorkloadSummary, ...]:
        """Compute live officer workloads in two single SQL queries (no N+1)."""
        ref_now = _to_utc(now or datetime.now(UTC))
        dept_filter = (
            department_code.strip().lower() if department_code and department_code.strip() else None
        )
        officer_conditions: list[Any] = []
        if dept_filter is not None:
            officer_conditions.append(department_officers_table.c.department_code == dept_filter)
        if not include_inactive:
            officer_conditions.append(department_officers_table.c.is_active.is_(True))
        officer_stmt = select(department_officers_table)
        if officer_conditions:
            officer_stmt = officer_stmt.where(and_(*officer_conditions))
        officer_stmt = officer_stmt.order_by(asc(department_officers_table.c.officer_id))
        try:
            async with self._db.session_scope() as (session, _):
                officer_rows = (await session.execute(officer_stmt)).mappings().all()
                agg_rows = await self._fetch_complaint_counts_by_dept_and_officer(
                    session=session,
                    department_code=dept_filter,
                    ref_now=ref_now,
                )
        except ServiceUnavailableError:
            raise
        except (SQLAlchemyError, OSError, TimeoutError) as exc:
            _logger.error(
                "Failed to aggregate officer workloads in PostgreSQL",
                extra={"context": {"error_type": type(exc).__name__}},
            )
            raise ServiceUnavailableError(
                "Database service is temporarily unavailable.",
                code="database_unavailable",
            ) from exc

        by_officer: dict[str, dict[str, int]] = {}
        for row in agg_rows:
            officer_id = row.get("officer_id")
            if not officer_id:
                continue
            bucket = by_officer.setdefault(
                str(officer_id),
                {"active": 0, "pending": 0, "overdue": 0, "urgent": 0},
            )
            bucket["active"] += int(row["active_count"] or 0)
            bucket["pending"] += int(row["pending_count"] or 0)
            bucket["overdue"] += int(row["overdue_count"] or 0)
            bucket["urgent"] += int(row["urgent_count"] or 0)

        summaries: list[OfficerWorkloadSummary] = []
        for o_row in officer_rows:
            officer = _row_to_officer(o_row)
            stats = by_officer.get(
                officer.officer_id,
                {"active": 0, "pending": 0, "overdue": 0, "urgent": 0},
            )
            active_count = stats["active"]
            ratio = round(active_count / max(officer.max_active_workload, 1), 4)
            summaries.append(
                OfficerWorkloadSummary(
                    officer=officer,
                    active_complaint_count=active_count,
                    pending_complaint_count=stats["pending"],
                    overdue_complaint_count=stats["overdue"],
                    urgent_complaint_count=stats["urgent"],
                    utilization_ratio=ratio,
                    is_at_capacity=active_count >= officer.max_active_workload,
                )
            )
        return tuple(summaries)

    async def get_department_workloads(
        self,
        *,
        department_code: str | None = None,
        now: datetime | None = None,
    ) -> tuple[DepartmentWorkloadSummary, ...]:
        """Compute live department workload & capacity indicators in bounded queries."""
        ref_now = _to_utc(now or datetime.now(UTC))
        dept_filter = (
            department_code.strip().lower() if department_code and department_code.strip() else None
        )
        dept_stmt = select(departments_table)
        if dept_filter is not None:
            dept_stmt = dept_stmt.where(departments_table.c.department_code == dept_filter)
        dept_stmt = dept_stmt.order_by(asc(departments_table.c.department_code))

        officer_stmt = select(department_officers_table)
        if dept_filter is not None:
            officer_stmt = officer_stmt.where(
                department_officers_table.c.department_code == dept_filter
            )
        try:
            async with self._db.session_scope() as (session, _):
                dept_rows = (await session.execute(dept_stmt)).mappings().all()
                officer_rows = (await session.execute(officer_stmt)).mappings().all()
                agg_rows = await self._fetch_complaint_counts_by_dept_and_officer(
                    session=session,
                    department_code=dept_filter,
                    ref_now=ref_now,
                )
        except ServiceUnavailableError:
            raise
        except (SQLAlchemyError, OSError, TimeoutError) as exc:
            _logger.error(
                "Failed to aggregate department workloads in PostgreSQL",
                extra={"context": {"error_type": type(exc).__name__}},
            )
            raise ServiceUnavailableError(
                "Database service is temporarily unavailable.",
                code="database_unavailable",
            ) from exc

        by_officer: dict[str, dict[str, int]] = {}
        by_dept_stats: dict[str, dict[str, int]] = {}
        for row in agg_rows:
            d_code = row.get("department_code")
            o_id = row.get("officer_id")
            if d_code:
                dbucket = by_dept_stats.setdefault(
                    str(d_code),
                    {"active": 0, "awaiting_officer": 0, "overdue": 0, "urgent": 0},
                )
                dbucket["active"] += int(row["active_count"] or 0)
                dbucket["awaiting_officer"] += int(row["awaiting_officer_count"] or 0)
                dbucket["overdue"] += int(row["overdue_count"] or 0)
                dbucket["urgent"] += int(row["urgent_count"] or 0)
            if o_id:
                obucket = by_officer.setdefault(
                    str(o_id),
                    {"active": 0, "pending": 0, "overdue": 0, "urgent": 0},
                )
                obucket["active"] += int(row["active_count"] or 0)
                obucket["pending"] += int(row["pending_count"] or 0)
                obucket["overdue"] += int(row["overdue_count"] or 0)
                obucket["urgent"] += int(row["urgent_count"] or 0)

        by_dept_workloads: dict[str, list[OfficerWorkloadSummary]] = {}
        for o_row in officer_rows:
            officer = _row_to_officer(o_row)
            ostats = by_officer.get(
                officer.officer_id,
                {"active": 0, "pending": 0, "overdue": 0, "urgent": 0},
            )
            active_count = ostats["active"]
            by_dept_workloads.setdefault(officer.department_code, []).append(
                OfficerWorkloadSummary(
                    officer=officer,
                    active_complaint_count=active_count,
                    pending_complaint_count=ostats["pending"],
                    overdue_complaint_count=ostats["overdue"],
                    urgent_complaint_count=ostats["urgent"],
                    utilization_ratio=round(active_count / max(officer.max_active_workload, 1), 4),
                    is_at_capacity=active_count >= officer.max_active_workload,
                )
            )

        summaries: list[DepartmentWorkloadSummary] = []
        for d_row in dept_rows:
            d_code = str(d_row["department_code"])
            d_stats = by_dept_stats.get(
                d_code,
                {"active": 0, "awaiting_officer": 0, "overdue": 0, "urgent": 0},
            )
            officers_here = by_dept_workloads.get(d_code, [])
            active_officers = [o for o in officers_here if o.officer.is_active]
            available_officers = [o for o in active_officers if o.officer.is_available]
            total_cap = sum(o.officer.max_active_workload for o in available_officers)
            avail_cap = sum(
                max(0, o.officer.max_active_workload - o.active_complaint_count)
                for o in available_officers
            )
            summaries.append(
                DepartmentWorkloadSummary(
                    department_code=d_code,
                    department_name=str(d_row["department_name"]),
                    is_active=bool(d_row["is_active"]),
                    total_active_complaints=d_stats["active"],
                    awaiting_officer_count=d_stats["awaiting_officer"],
                    overdue_count=d_stats["overdue"],
                    urgent_count=d_stats["urgent"],
                    active_officers_count=len(active_officers),
                    available_officers_count=len(available_officers),
                    total_capacity=total_cap,
                    available_capacity=avail_cap,
                    workload_imbalance_detected=_compute_imbalance(
                        available_officers,
                        d_stats["awaiting_officer"],
                    ),
                )
            )
        return tuple(summaries)

    async def record_assignment(
        self,
        record: ComplaintAssignmentRecord,
    ) -> ComplaintAssignmentRecord:
        """Append immutable assignment history entry idempotently."""
        try:
            async with self._db.session_scope() as (session, _):
                if record.idempotency_key is not None:
                    existing_stmt = select(complaint_assignments_table).where(
                        complaint_assignments_table.c.idempotency_key == record.idempotency_key
                    )
                    existing_row = (await session.execute(existing_stmt)).mappings().one_or_none()
                    if existing_row is not None:
                        return _row_to_assignment(existing_row)

                insert_stmt = (
                    complaint_assignments_table.insert()
                    .values(
                        assignment_id=record.assignment_id,
                        complaint_id=record.complaint_id,
                        previous_department_code=record.previous_department_code,
                        new_department_code=record.new_department_code,
                        previous_officer_id=record.previous_officer_id,
                        new_officer_id=record.new_officer_id,
                        assignment_source=record.assignment_source.value,
                        routing_status=record.routing_status.value,
                        reason=record.reason,
                        internal_remark=record.internal_remark,
                        actor_type=record.actor_type.value,
                        actor_id=record.actor_id,
                        policy_decision_id=record.policy_decision_id,
                        idempotency_key=record.idempotency_key,
                        metadata=record.metadata,
                        created_at=record.created_at,
                    )
                    .returning(*complaint_assignments_table.c)
                )
                try:
                    async with session.begin_nested():
                        row = (await session.execute(insert_stmt)).mappings().one()
                        return _row_to_assignment(row)
                except IntegrityError:
                    if record.idempotency_key is not None:
                        existing_stmt = select(complaint_assignments_table).where(
                            complaint_assignments_table.c.idempotency_key == record.idempotency_key
                        )
                        existing_row = (
                            (await session.execute(existing_stmt)).mappings().one_or_none()
                        )
                        if existing_row is not None:
                            return _row_to_assignment(existing_row)
                    raise
        except ServiceUnavailableError:
            raise
        except IntegrityError as exc:
            orig_msg = str(getattr(exc, "orig", exc)).lower()
            if "fk_complaint_assignments_complaint_id" in orig_msg:
                raise NotFoundError(f"Complaint '{record.complaint_id}' was not found.") from exc
            raise ValidationAppError(
                "Assignment history record violated database integrity constraints.",
                code="assignment_history_integrity_error",
            ) from exc
        except (SQLAlchemyError, OSError, TimeoutError) as exc:
            _logger.error(
                "Failed to persist complaint assignment history in PostgreSQL",
                extra={"context": {"error_type": type(exc).__name__}},
            )
            raise ServiceUnavailableError(
                "Database service is temporarily unavailable.",
                code="database_unavailable",
            ) from exc

    async def list_assignments_for_complaint(
        self,
        complaint_id: str,
    ) -> tuple[ComplaintAssignmentRecord, ...]:
        """List immutable assignment history entries oldest first."""
        stmt = (
            select(complaint_assignments_table)
            .where(complaint_assignments_table.c.complaint_id == complaint_id)
            .order_by(
                asc(complaint_assignments_table.c.created_at),
                asc(complaint_assignments_table.c.assignment_id),
            )
        )
        try:
            async with self._db.session_scope() as (session, _):
                rows = (await session.execute(stmt)).mappings().all()
                return tuple(_row_to_assignment(row) for row in rows)
        except ServiceUnavailableError:
            raise
        except (SQLAlchemyError, OSError, TimeoutError) as exc:
            _logger.error(
                "Failed to list assignment history from PostgreSQL",
                extra={"context": {"error_type": type(exc).__name__}},
            )
            raise ServiceUnavailableError(
                "Database service is temporarily unavailable.",
                code="database_unavailable",
            ) from exc
