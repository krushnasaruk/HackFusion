"""PostgreSQL persistence repository for policy versions and immutable policy decisions."""

from __future__ import annotations

import logging
from datetime import UTC, datetime
from typing import Any
from uuid import UUID

from sqlalchemy import desc, select, update
from sqlalchemy.engine import RowMapping
from sqlalchemy.exc import IntegrityError, SQLAlchemyError

from app.core.errors import ConflictError, ServiceUnavailableError, ValidationAppError
from app.core.logging import APP_LOGGER_NAME
from app.database.engine import DatabaseManager
from app.database.tables import policy_decisions_table, policy_versions_table
from app.models.enums import ActorType
from app.models.master_data import PolicyVersionRecord
from app.policy.models import DepartmentCandidate, PolicyAction, PolicyDecision

_repo_logger = logging.getLogger(f"{APP_LOGGER_NAME}.policy_repository")


def _to_utc(dt: datetime) -> datetime:
    if dt.tzinfo is None:
        return dt.replace(tzinfo=UTC)
    return dt.astimezone(UTC)


def _row_to_policy_version(row: RowMapping) -> PolicyVersionRecord:
    raw_cfg: Any = row["configuration"]
    return PolicyVersionRecord(
        id=row["id"],
        version=str(row["version"]),
        configuration=dict(raw_cfg) if isinstance(raw_cfg, dict) else {},
        effective_at=_to_utc(row["effective_at"]),
        created_at=_to_utc(row["created_at"]),
        created_by=str(row["created_by"]),
        is_active=bool(row["is_active"]),
    )


def _row_to_policy_decision(row: RowMapping) -> PolicyDecision:
    raw_candidates: Any = row["department_candidates"] or []
    raw_selected: Any = row["selected_department"]
    candidates = tuple(DepartmentCandidate.model_validate(item) for item in raw_candidates)
    selected = (
        DepartmentCandidate.model_validate(raw_selected) if raw_selected is not None else None
    )
    return PolicyDecision(
        decision_id=row["decision_id"],
        complaint_id=str(row["complaint_id"]) if row["complaint_id"] is not None else None,
        policy_version=str(row["policy_version"]),
        category_code=str(row["category_code"]) if row["category_code"] is not None else None,
        subcategory_code=(
            str(row["subcategory_code"]) if row["subcategory_code"] is not None else None
        ),
        jurisdiction=str(row["jurisdiction"]) if row["jurisdiction"] is not None else None,
        taluka=str(row["taluka"]) if row["taluka"] is not None else None,
        confidence_input=(
            float(row["confidence_input"]) if row["confidence_input"] is not None else None
        ),
        confidence_threshold=float(row["confidence_threshold"]),
        sla_days=int(row["sla_days"]) if row["sla_days"] is not None else None,
        department_candidates=candidates,
        selected_department=selected,
        requires_human_review=bool(row["requires_human_review"]),
        identity_hiding_required=bool(row["identity_hiding_required"]),
        sensitive=bool(row["sensitive"]),
        auto_resolution_allowed=bool(row["auto_resolution_allowed"]),
        permitted_actions=tuple(PolicyAction(str(x)) for x in (row["permitted_actions"] or [])),
        blocked_actions=tuple(PolicyAction(str(x)) for x in (row["blocked_actions"] or [])),
        decision_reasons=tuple(str(r) for r in (row["decision_reasons"] or [])),
        identity_protection_applied=bool(row["identity_hiding_required"]),
        protected_identity_preview=(
            str(row["protected_identity_preview"])
            if row["protected_identity_preview"] is not None
            else None
        ),
        requested_by_actor_id=str(row["requested_by_actor_id"]),
        requested_by_actor_type=ActorType(str(row["requested_by_actor_type"])),
        requested_by_component_id=(
            str(row["requested_by_component_id"])
            if row["requested_by_component_id"] is not None
            else None
        ),
        evaluated_by_component=str(row["evaluated_by_component"]),
        created_at=_to_utc(row["created_at"]),
    )


class PostgreSQLPolicyRepository:
    """Durable PostgreSQL PolicyRepository preserving versioned immutable decisions."""

    def __init__(self, db_manager: DatabaseManager) -> None:
        self._db = db_manager

    async def get_active_policy_version(self) -> PolicyVersionRecord:
        """Return currently active policy configuration row."""
        stmt = (
            select(policy_versions_table)
            .where(policy_versions_table.c.is_active.is_(True))
            .limit(1)
        )
        try:
            async with self._db.session_scope() as (session, _):
                row = (await session.execute(stmt)).mappings().one_or_none()
                if row is None:
                    raise ServiceUnavailableError(
                        "No active policy version configured.",
                        code="policy_version_unavailable",
                    )
                return _row_to_policy_version(row)
        except ServiceUnavailableError:
            raise
        except (SQLAlchemyError, OSError, TimeoutError) as exc:
            _repo_logger.error(
                "Failed loading active policy version",
                extra={"context": {"error_type": type(exc).__name__}},
            )
            raise ServiceUnavailableError(
                "Database service is temporarily unavailable.",
                code="database_unavailable",
            ) from exc

    async def get_policy_version(self, version: str) -> PolicyVersionRecord | None:
        """Fetch a specific policy version by name."""
        stmt = select(policy_versions_table).where(
            policy_versions_table.c.version == version.strip()
        )
        try:
            async with self._db.session_scope() as (session, _):
                row = (await session.execute(stmt)).mappings().one_or_none()
                return _row_to_policy_version(row) if row is not None else None
        except ServiceUnavailableError:
            raise
        except (SQLAlchemyError, OSError, TimeoutError) as exc:
            _repo_logger.error(
                "Failed loading policy version",
                extra={"context": {"error_type": type(exc).__name__}},
            )
            raise ServiceUnavailableError(
                "Database service is temporarily unavailable.",
                code="database_unavailable",
            ) from exc

    async def list_policy_versions(
        self,
        *,
        limit: int = 50,
        offset: int = 0,
    ) -> tuple[PolicyVersionRecord, ...]:
        """List policy versions ordered newest first."""
        if limit < 1 or offset < 0:
            raise ValidationAppError("Pagination bounds must satisfy limit >= 1 and offset >= 0.")
        stmt = (
            select(policy_versions_table)
            .order_by(
                desc(policy_versions_table.c.effective_at),
                desc(policy_versions_table.c.created_at),
            )
            .limit(limit)
            .offset(offset)
        )
        try:
            async with self._db.session_scope() as (session, _):
                rows = (await session.execute(stmt)).mappings().all()
                return tuple(_row_to_policy_version(row) for row in rows)
        except ServiceUnavailableError:
            raise
        except (SQLAlchemyError, OSError, TimeoutError) as exc:
            _repo_logger.error(
                "Failed listing policy versions",
                extra={"context": {"error_type": type(exc).__name__}},
            )
            raise ServiceUnavailableError(
                "Database service is temporarily unavailable.",
                code="database_unavailable",
            ) from exc

    async def create_policy_version(
        self,
        record: PolicyVersionRecord,
        *,
        activate: bool = True,
    ) -> PolicyVersionRecord:
        """Create a new traceable policy version without mutating historical decisions."""
        try:
            async with self._db.transaction(), self._db.session_scope() as (session, _):
                if activate:
                    await session.execute(
                        update(policy_versions_table)
                        .where(policy_versions_table.c.is_active.is_(True))
                        .values(is_active=False)
                    )
                stored = record.model_copy(update={"is_active": activate})
                await session.execute(
                    policy_versions_table.insert().values(
                        id=stored.id,
                        version=stored.version,
                        configuration=stored.configuration,
                        effective_at=stored.effective_at,
                        created_at=stored.created_at,
                        created_by=stored.created_by,
                        is_active=stored.is_active,
                    )
                )
                return stored
        except IntegrityError as exc:
            raise ConflictError(
                f"Policy version '{record.version}' already exists.",
                code="policy_version_exists",
            ) from exc
        except ServiceUnavailableError:
            raise
        except (SQLAlchemyError, OSError, TimeoutError) as exc:
            _repo_logger.error(
                "Failed creating policy version",
                extra={"context": {"error_type": type(exc).__name__}},
            )
            raise ServiceUnavailableError(
                "Database service is temporarily unavailable.",
                code="database_unavailable",
            ) from exc

    async def save_decision(self, decision: PolicyDecision) -> None:
        """Persist an immutable policy decision row."""
        stmt = policy_decisions_table.insert().values(
            decision_id=decision.decision_id,
            complaint_id=decision.complaint_id,
            policy_version=decision.policy_version,
            category_code=decision.category_code,
            subcategory_code=decision.subcategory_code,
            jurisdiction=decision.jurisdiction,
            taluka=decision.taluka,
            confidence_input=decision.confidence_input,
            confidence_threshold=decision.confidence_threshold,
            sla_days=decision.sla_days,
            department_candidates=[
                c.model_dump(mode="json") for c in decision.department_candidates
            ],
            selected_department=(
                decision.selected_department.model_dump(mode="json")
                if decision.selected_department is not None
                else None
            ),
            requires_human_review=decision.requires_human_review,
            identity_hiding_required=decision.identity_hiding_required,
            sensitive=decision.sensitive,
            auto_resolution_allowed=decision.auto_resolution_allowed,
            permitted_actions=[a.value for a in decision.permitted_actions],
            blocked_actions=[a.value for a in decision.blocked_actions],
            decision_reasons=list(decision.decision_reasons),
            protected_identity_preview=decision.protected_identity_preview,
            requested_by_actor_id=decision.requested_by_actor_id,
            requested_by_actor_type=decision.requested_by_actor_type.value,
            requested_by_component_id=decision.requested_by_component_id,
            evaluated_by_component=decision.evaluated_by_component,
            created_at=decision.created_at,
        )
        try:
            async with self._db.session_scope() as (session, _), session.begin_nested():
                await session.execute(stmt)
        except IntegrityError as exc:
            raise ValidationAppError(
                "Policy decision violated database safety constraints.",
                code="policy_decision_integrity_error",
            ) from exc
        except ServiceUnavailableError:
            raise
        except (SQLAlchemyError, OSError, TimeoutError) as exc:
            _repo_logger.error(
                "Failed saving policy decision",
                extra={"context": {"error_type": type(exc).__name__}},
            )
            raise ServiceUnavailableError(
                "Database service is temporarily unavailable.",
                code="database_unavailable",
            ) from exc

    async def get_decision(self, decision_id: UUID) -> PolicyDecision | None:
        """Retrieve an immutable historical policy decision by UUID."""
        stmt = select(policy_decisions_table).where(
            policy_decisions_table.c.decision_id == decision_id
        )
        try:
            async with self._db.session_scope() as (session, _):
                row = (await session.execute(stmt)).mappings().one_or_none()
                return _row_to_policy_decision(row) if row is not None else None
        except ServiceUnavailableError:
            raise
        except (SQLAlchemyError, OSError, TimeoutError) as exc:
            _repo_logger.error(
                "Failed fetching policy decision",
                extra={"context": {"error_type": type(exc).__name__}},
            )
            raise ServiceUnavailableError(
                "Database service is temporarily unavailable.",
                code="database_unavailable",
            ) from exc

    async def list_decisions_for_complaint(
        self,
        complaint_id: str,
        *,
        limit: int = 50,
        offset: int = 0,
    ) -> tuple[PolicyDecision, ...]:
        """List historical decisions linked to complaint_id ordered newest first."""
        if limit < 1 or offset < 0:
            raise ValidationAppError("Pagination bounds must satisfy limit >= 1 and offset >= 0.")
        stmt = (
            select(policy_decisions_table)
            .where(policy_decisions_table.c.complaint_id == complaint_id)
            .order_by(
                desc(policy_decisions_table.c.created_at),
                desc(policy_decisions_table.c.decision_id),
            )
            .limit(limit)
            .offset(offset)
        )
        try:
            async with self._db.session_scope() as (session, _):
                rows = (await session.execute(stmt)).mappings().all()
                return tuple(_row_to_policy_decision(row) for row in rows)
        except ServiceUnavailableError:
            raise
        except (SQLAlchemyError, OSError, TimeoutError) as exc:
            _repo_logger.error(
                "Failed listing policy decisions for complaint",
                extra={"context": {"error_type": type(exc).__name__}},
            )
            raise ServiceUnavailableError(
                "Database service is temporarily unavailable.",
                code="database_unavailable",
            ) from exc
