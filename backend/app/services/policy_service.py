"""Service orchestrating deterministic policy evaluation, persistence, and auditing."""

from __future__ import annotations

import logging
from collections.abc import Sequence
from uuid import UUID, uuid4

from app.core.config import Settings
from app.core.errors import NotFoundError, ValidationAppError
from app.core.logging import APP_LOGGER_NAME
from app.core.security import mask_identifier
from app.database.engine import NoOpTransactionManager, TransactionManager
from app.interfaces.audit import AuditSink
from app.interfaces.clock import Clock
from app.interfaces.master_data import MasterDataRepository
from app.interfaces.policy import PolicyRepository
from app.models.audit import AuditEntry
from app.models.enums import ActorType
from app.models.master_data import (
    CategoryDepartmentMappingRecord,
    DepartmentRecord,
    GrievanceCategoryRecord,
    PolicyVersionRecord,
)
from app.policy.engine import DeterministicPolicyEngine
from app.policy.models import (
    DETERMINISTIC_POLICY_COMPONENT_ID,
    PolicyDecision,
    PolicyEvaluationInput,
)

_policy_logger = logging.getLogger(f"{APP_LOGGER_NAME}.policy")


def _aggregate_subcategory_policy(
    rows: Sequence[GrievanceCategoryRecord],
) -> GrievanceCategoryRecord:
    """Conservatively aggregate policy constraints across all active rows of a category."""
    primary = rows[0]
    return primary.model_copy(
        update={
            "subcategory_code": None,
            "subcategory_name": None,
            "is_sensitive": any(r.is_sensitive for r in rows),
            "requires_identity_hiding": any(r.requires_identity_hiding for r in rows),
            # When a category contains multiple active subcategories and none was explicitly
            # chosen, fail closed to human review and disable automated resolution.
            "requires_human_review": True,
            "auto_resolution_allowed": False,
            "default_sla_days": min(r.default_sla_days for r in rows),
        }
    )


class PolicyService:
    """Authoritative policy service coordinating evaluation, storage, and audit trails."""

    def __init__(
        self,
        *,
        master_repo: MasterDataRepository,
        policy_repo: PolicyRepository,
        audit_sink: AuditSink,
        clock: Clock,
        settings: Settings,
        transaction_manager: TransactionManager | None = None,
        engine: DeterministicPolicyEngine | None = None,
    ) -> None:
        self._master_repo = master_repo
        self._policy_repo = policy_repo
        self._audit_sink = audit_sink
        self._clock = clock
        self._settings = settings
        self._tx = (
            transaction_manager if transaction_manager is not None else NoOpTransactionManager()
        )
        self._engine = engine if engine is not None else DeterministicPolicyEngine()

    async def _collect_multi_subcategory_mappings(
        self,
        active_rows: Sequence[GrievanceCategoryRecord],
    ) -> tuple[tuple[tuple[CategoryDepartmentMappingRecord, DepartmentRecord], ...], bool]:
        """Collect mappings across multiple active rows and flag conflicting routing targets."""
        seen_pairs: dict[
            tuple[str, str | None, str | None],
            tuple[CategoryDepartmentMappingRecord, DepartmentRecord],
        ] = {}
        distinct_top_departments: set[str] = set()
        rows_with_mappings = 0
        for row_item in active_rows:
            row_pairs = await self._master_repo.list_mappings_for_category(
                row_item.id,
                active_only=True,
            )
            if row_pairs:
                rows_with_mappings += 1
                has_primary = any(mp.is_primary for mp, _ in row_pairs)
                if has_primary:
                    for mp, dept in row_pairs:
                        if mp.is_primary:
                            distinct_top_departments.add(dept.department_code)
                else:
                    min_priority = min(mp.priority for mp, _ in row_pairs)
                    for mp, dept in row_pairs:
                        if mp.priority == min_priority:
                            distinct_top_departments.add(dept.department_code)
            for mp, dept in row_pairs:
                key = (dept.department_code, dept.jurisdiction, dept.taluka)
                prev = seen_pairs.get(key)
                if prev is None or (mp.priority, not mp.is_primary) < (
                    prev[0].priority,
                    not prev[0].is_primary,
                ):
                    seen_pairs[key] = (mp, dept)
        ambiguous_routing = len(distinct_top_departments) > 1 or (
            0 < rows_with_mappings < len(active_rows)
        )
        return tuple(seen_pairs.values()), ambiguous_routing

    async def evaluate(
        self,
        evaluation_input: PolicyEvaluationInput,
        *,
        request_id: str | None = None,
    ) -> PolicyDecision:
        """Evaluate, persist, and audit a deterministic policy decision atomically."""
        now = self._clock.now_utc()
        decision_id = uuid4()

        async with self._tx.transaction():
            policy_version = await self._policy_repo.get_active_policy_version()

            category: GrievanceCategoryRecord | None = None
            mapping_pairs: tuple[tuple[CategoryDepartmentMappingRecord, DepartmentRecord], ...] = ()
            ambiguous_routing = False
            if evaluation_input.category_code is not None:
                if evaluation_input.subcategory_code is not None:
                    try:
                        category = await self._master_repo.get_grievance_category(
                            evaluation_input.category_code,
                            subcategory_code=evaluation_input.subcategory_code,
                            active_only=False,
                        )
                    except ValueError:
                        category = None
                    if category is not None and category.is_active:
                        mapping_pairs = await self._master_repo.list_mappings_for_category(
                            category.id,
                            active_only=True,
                        )
                else:
                    try:
                        active_rows = await self._master_repo.list_by_category_code(
                            evaluation_input.category_code,
                            active_only=True,
                        )
                    except ValueError:
                        active_rows = ()

                    if not active_rows:
                        try:
                            category = await self._master_repo.get_grievance_category(
                                evaluation_input.category_code,
                                subcategory_code=None,
                                active_only=False,
                            )
                        except ValueError:
                            category = None
                    elif len(active_rows) == 1:
                        category = active_rows[0]
                        mapping_pairs = await self._master_repo.list_mappings_for_category(
                            category.id,
                            active_only=True,
                        )
                    else:
                        category = _aggregate_subcategory_policy(active_rows)
                        (
                            mapping_pairs,
                            ambiguous_routing,
                        ) = await self._collect_multi_subcategory_mappings(active_rows)

            decision = self._engine.evaluate(
                decision_id=decision_id,
                evaluation_input=evaluation_input,
                category=category,
                mapping_pairs=mapping_pairs,
                policy_version=policy_version,
                now=now,
                ambiguous_routing=ambiguous_routing,
            )
            await self._policy_repo.save_decision(decision)

            audit_metadata = {
                "decision_id": str(decision.decision_id),
                "policy_version": decision.policy_version,
                "category_code": decision.category_code,
                "subcategory_code": decision.subcategory_code,
                "department_candidates": [
                    c.department_code for c in decision.department_candidates
                ],
                "selected_department": (
                    decision.selected_department.department_code
                    if decision.selected_department is not None
                    else None
                ),
                "confidence_input": decision.confidence_input,
                "confidence_threshold": decision.confidence_threshold,
                "sensitive": decision.sensitive,
                "identity_hiding_required": decision.identity_hiding_required,
                "requires_human_review": decision.requires_human_review,
                "auto_resolution_allowed": decision.auto_resolution_allowed,
                "permitted_actions": [a.value for a in decision.permitted_actions],
                "blocked_actions": [a.value for a in decision.blocked_actions],
                "decision_reasons": list(decision.decision_reasons),
                "requested_by_actor_type": decision.requested_by_actor_type.value,
                "requested_by_actor_id": (
                    mask_identifier(decision.requested_by_actor_id)
                    if decision.identity_hiding_required
                    else decision.requested_by_actor_id
                ),
                "requested_by_component_id": decision.requested_by_component_id,
                "evaluated_by_component": decision.evaluated_by_component,
            }

            # Deterministic policy evaluation is recorded as ActorType.SYSTEM; when an AI
            # component initiates the check, its distinct identity is preserved in metadata.
            await self._audit_sink.record(
                AuditEntry(
                    complaint_id=decision.complaint_id,
                    actor_type=ActorType.SYSTEM,
                    actor_id=f"system:{DETERMINISTIC_POLICY_COMPONENT_ID}",
                    action="policy_evaluated",
                    timestamp=now,
                    component_id=DETERMINISTIC_POLICY_COMPONENT_ID,
                    reason="; ".join(decision.decision_reasons),
                    confidence=decision.confidence_input,
                    request_id=request_id,
                    metadata=audit_metadata,
                )
            )

        _policy_logger.info(
            "Policy evaluation recorded",
            extra={
                "context": {
                    "decision_id": str(decision.decision_id),
                    "policy_version": decision.policy_version,
                    "sensitive": decision.sensitive,
                    "requires_human_review": decision.requires_human_review,
                }
            },
        )
        return decision

    async def get_decision(self, decision_id: UUID) -> PolicyDecision:
        """Retrieve an immutable historical policy decision."""
        decision = await self._policy_repo.get_decision(decision_id)
        if decision is None:
            raise NotFoundError(f"Policy decision '{decision_id}' was not found.")
        return decision

    async def list_versions(
        self,
        *,
        limit: int = 50,
        offset: int = 0,
    ) -> tuple[tuple[PolicyVersionRecord, ...], bool]:
        """List policy versions with pagination."""
        if limit < 1 or limit > 200 or offset < 0:
            raise ValidationAppError(
                "Pagination bounds must satisfy 1 <= limit <= 200, offset >= 0."
            )
        rows = await self._policy_repo.list_policy_versions(limit=limit + 1, offset=offset)
        return rows[:limit], len(rows) > limit

    async def create_version(
        self,
        *,
        version: str,
        confidence_threshold: float,
        default_human_review: bool,
        activate: bool,
        created_by: str,
        request_id: str | None = None,
    ) -> PolicyVersionRecord:
        """Create a new traceable policy configuration version without mutating old decisions."""
        if self._settings.environment.value == "production" and not default_human_review:
            raise ValidationAppError(
                "default_human_review cannot be disabled in production.",
                code="invalid_policy_configuration",
            )
        now = self._clock.now_utc()
        record = PolicyVersionRecord(
            id=uuid4(),
            version=version,
            configuration={
                "confidence_threshold": confidence_threshold,
                "default_human_review": default_human_review,
                "never_auto_reject": True,
                "sensitive_requires_human_review": True,
            },
            effective_at=now,
            created_at=now,
            created_by=created_by,
            is_active=activate,
        )
        async with self._tx.transaction():
            stored = await self._policy_repo.create_policy_version(record, activate=activate)
            await self._audit_sink.record(
                AuditEntry(
                    actor_type=ActorType.USER,
                    actor_id=created_by,
                    action="policy_version_created",
                    timestamp=now,
                    request_id=request_id,
                    metadata={
                        "policy_version": stored.version,
                        "activated": stored.is_active,
                        "confidence_threshold": stored.confidence_threshold,
                        "default_human_review": stored.default_human_review,
                    },
                )
            )
        return stored
