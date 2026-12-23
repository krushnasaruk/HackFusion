"""Deterministic department routing, least-loaded officer assignment, and reclassification."""

from __future__ import annotations

import asyncio
import csv
import io
import logging
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any
from uuid import uuid4

from app.core.errors import AuthorizationError, ConflictError, NotFoundError, ValidationAppError
from app.core.logging import APP_LOGGER_NAME
from app.core.security import ActorContext, mask_identifier
from app.database.engine import NoOpTransactionManager, TransactionManager
from app.interfaces.assignment import AssignmentRepository
from app.interfaces.audit import AuditSink
from app.interfaces.clock import Clock
from app.interfaces.complaint import ComplaintRepository
from app.interfaces.master_data import MasterDataRepository
from app.interfaces.policy import PolicyRepository
from app.interfaces.prediction import PredictionRepository
from app.models.assignment import (
    ComplaintAssignmentRecord,
    DepartmentOfficerRecord,
    DepartmentWorkloadSummary,
    OfficerWorkloadSummary,
)
from app.models.audit import AuditEntry
from app.models.complaint import ComplaintRecord
from app.models.enums import (
    ActorType,
    AssignmentSource,
    Channel,
    ComplaintStatus,
    NotificationEventType,
    Role,
    RoutingStatus,
    UrgencyLevel,
)
from app.models.ids import parse_complaint_id
from app.models.master_data import GrievanceCategoryRecord
from app.models.prediction import (
    ProactiveRecommendationRecord,
    RecommendationStatus,
    RecommendationTargetType,
    RecommendationType,
    RiskLevel,
)
from app.notifications.service import UnifiedNotificationService
from app.notifications.webhook_dispatcher import DepartmentWebhookDispatcher
from app.policy.models import PolicyDecision, PolicyEvaluationInput
from app.realtime.broker import RealtimeEventBroker
from app.services.policy_service import PolicyService

_logger = logging.getLogger(f"{APP_LOGGER_NAME}.assignment")

OFFICER_CSV_REQUIRED_HEADERS: tuple[str, ...] = (
    "officer_id",
    "display_name",
    "department_code",
    "jurisdiction",
    "taluka",
    "category_specializations",
    "is_supervisor",
    "is_active",
    "is_available",
    "max_active_workload",
    "source_version",
)


@dataclass(frozen=True, slots=True)
class OfficerImportSummary:
    """Idempotent officer directory CSV import summary."""

    officers_upserted: int
    source_version: str
    officer_ids: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class AssignmentExecutionResult:
    """Atomic routing/assignment result carrying post-commit side-effect context."""

    complaint: ComplaintRecord
    assignment: ComplaintAssignmentRecord
    previous_department_code: str | None
    previous_officer_id: str | None
    routing_recommendation_created: bool = False
    reclassified_from_category: str | None = None


def _parse_bool(raw: str, *, field_name: str, row_number: int) -> bool:
    norm = raw.strip().lower()
    if norm in {"true", "1", "yes", "y"}:
        return True
    if norm in {"false", "0", "no", "n"}:
        return False
    raise ValidationAppError(
        f"Officer CSV row {row_number}: invalid boolean '{raw}' for '{field_name}'.",
        code="invalid_officer_csv",
    )


def parse_officers_csv(csv_text: str, *, now: datetime) -> list[DepartmentOfficerRecord]:
    """Validate and parse department officer directory CSV rows strictly."""
    if not csv_text or not csv_text.strip():
        raise ValidationAppError("Officer CSV payload cannot be empty.", code="invalid_officer_csv")
    reader = csv.DictReader(io.StringIO(csv_text.strip()))
    fieldnames = tuple(name.strip() for name in (reader.fieldnames or ()))
    missing = [col for col in OFFICER_CSV_REQUIRED_HEADERS if col not in fieldnames]
    if missing:
        raise ValidationAppError(
            f"Officer CSV is missing required headers: {missing}",
            code="invalid_officer_csv",
        )
    ts = now.astimezone(UTC) if now.tzinfo is not None else now.replace(tzinfo=UTC)
    seen_ids: set[str] = set()
    records: list[DepartmentOfficerRecord] = []
    for idx, row in enumerate(reader, start=2):
        cleaned = {
            str(k).strip(): (v.strip() if isinstance(v, str) else "") for k, v in row.items()
        }
        if not any(cleaned.values()):
            continue
        officer_id = cleaned["officer_id"]
        if officer_id in seen_ids:
            raise ValidationAppError(
                f"Officer CSV row {idx}: duplicate officer_id '{officer_id}'.",
                code="duplicate_officer_id",
            )
        seen_ids.add(officer_id)
        try:
            max_cap = int(cleaned["max_active_workload"])
        except ValueError as exc:
            raise ValidationAppError(
                f"Officer CSV row {idx}: invalid integer max_active_workload.",
                code="invalid_officer_csv",
            ) from exc
        raw_specs = cleaned.get("category_specializations", "")
        specs = tuple(part.strip().lower() for part in raw_specs.split("|") if part.strip())
        try:
            record = DepartmentOfficerRecord(
                officer_id=officer_id,
                display_name=cleaned["display_name"],
                department_code=cleaned["department_code"],
                jurisdiction=cleaned["jurisdiction"] or None,
                taluka=cleaned["taluka"] or None,
                category_specializations=specs,
                is_supervisor=_parse_bool(
                    cleaned["is_supervisor"], field_name="is_supervisor", row_number=idx
                ),
                is_active=_parse_bool(cleaned["is_active"], field_name="is_active", row_number=idx),
                is_available=_parse_bool(
                    cleaned["is_available"], field_name="is_available", row_number=idx
                ),
                max_active_workload=max_cap,
                source_version=cleaned["source_version"] or "synthetic-demo-v1",
                created_at=ts,
                updated_at=ts,
            )
        except Exception as exc:
            raise ValidationAppError(
                f"Officer CSV row {idx} validation failed: {exc}",
                code="invalid_officer_csv",
            ) from exc
        records.append(record)
    if not records:
        raise ValidationAppError(
            "Officer CSV contains no valid officer rows.",
            code="invalid_officer_csv",
        )
    return records


def _specialization_rank(
    officer: DepartmentOfficerRecord,
    *,
    category_code: str,
    subcategory_code: str | None,
) -> tuple[bool, int]:
    """Return (is_unrelated_specialty, preference_rank) deterministically."""
    specs = officer.category_specializations
    if not specs:
        return False, 2
    norm_sub = subcategory_code.strip().lower() if subcategory_code else None
    norm_cat = category_code.strip().lower()
    if norm_sub and norm_sub in specs:
        return False, 0
    if norm_cat in specs:
        return False, 1
    return True, 3


def _geo_match_flags(
    candidates: Sequence[OfficerWorkloadSummary],
    *,
    location: str,
) -> tuple[bool, dict[str, int]]:
    loc_lower = location.strip().lower()
    ranks: dict[str, int] = {}
    any_explicit_match = False
    for entry in candidates:
        o = entry.officer
        taluka = o.taluka.strip().lower() if o.taluka else ""
        jurisdiction = o.jurisdiction.strip().lower() if o.jurisdiction else ""
        matched = bool(
            (taluka and taluka in loc_lower) or (jurisdiction and jurisdiction in loc_lower)
        )
        if matched:
            any_explicit_match = True
            ranks[o.officer_id] = 0
        elif not taluka and not jurisdiction:
            ranks[o.officer_id] = 1
        else:
            ranks[o.officer_id] = 2
    if not any_explicit_match:
        return False, {entry.officer.officer_id: 0 for entry in candidates}
    return True, ranks


class AssignmentEngineService:
    """Authoritative deterministic engine for department routing and officer load-balancing."""

    def __init__(
        self,
        *,
        complaint_repository: ComplaintRepository,
        assignment_repository: AssignmentRepository,
        master_data_repository: MasterDataRepository,
        audit_sink: AuditSink,
        clock: Clock,
        transaction_manager: TransactionManager | None = None,
        policy_repository: PolicyRepository | None = None,
        policy_service: PolicyService | None = None,
        prediction_repository: PredictionRepository | None = None,
        notification_service: UnifiedNotificationService | None = None,
        realtime_broker: RealtimeEventBroker | None = None,
        department_webhook_dispatcher: DepartmentWebhookDispatcher | None = None,
    ) -> None:
        self._complaints = complaint_repository
        self._assignments = assignment_repository
        self._master_repo = master_data_repository
        self._audit = audit_sink
        self._clock = clock
        self._tx = transaction_manager or NoOpTransactionManager()
        self._policy_repo = policy_repository
        self._policy_service = policy_service
        self._prediction_repo = prediction_repository
        self._notifications = notification_service
        self._realtime = realtime_broker
        self._department_webhooks = department_webhook_dispatcher
        self._inproc_lock = asyncio.Lock()

    def _schedule_realtime(
        self,
        *,
        event_type: str,
        complaint_id: str,
        department_code: str | None,
        originating_channel: Channel,
        target_roles: tuple[Role, ...],
        target_actor_ids: tuple[str, ...],
        payload: dict[str, Any],
    ) -> None:
        if self._realtime is None:
            return
        broker = self._realtime

        async def _publish() -> None:
            await broker.publish(
                event_type=event_type,
                complaint_id=complaint_id,
                department_code=department_code,
                originating_channel=originating_channel,
                target_roles=target_roles,
                target_actor_ids=target_actor_ids,
                payload=payload,
            )

        self._tx.after_commit(_publish)

    def _rank_eligible_officers(
        self,
        workloads: Sequence[OfficerWorkloadSummary],
        *,
        category_code: str,
        subcategory_code: str | None,
        location: str,
        default_assignee: str | None,
        exclude_ids: set[str],
    ) -> list[OfficerWorkloadSummary]:
        eligible = [
            entry
            for entry in workloads
            if entry.officer.officer_id not in exclude_ids
            and entry.officer.is_active
            and entry.officer.is_available
            and not entry.is_at_capacity
        ]
        if not eligible:
            return []
        _, geo_ranks = _geo_match_flags(eligible, location=location)
        default_norm = default_assignee.strip() if default_assignee else None

        def _sort_key(entry: OfficerWorkloadSummary) -> tuple[Any, ...]:
            o = entry.officer
            unrelated_spec, spec_rank = _specialization_rank(
                o,
                category_code=category_code,
                subcategory_code=subcategory_code,
            )
            geo_rank = geo_ranks.get(o.officer_id, 0)
            not_default = 0 if default_norm and o.officer_id == default_norm else 1
            return (
                geo_rank,
                unrelated_spec,
                entry.active_complaint_count,
                entry.overdue_complaint_count,
                spec_rank,
                o.is_supervisor,
                not_default,
                o.officer_id,
            )

        return sorted(eligible, key=_sort_key)

    async def _select_and_lock_officer(
        self,
        *,
        department_code: str,
        category_code: str,
        subcategory_code: str | None,
        location: str,
        default_assignee: str | None,
        now: datetime,
    ) -> DepartmentOfficerRecord | None:
        excluded: set[str] = set()
        for _ in range(8):
            workloads = await self._assignments.get_officer_workloads(
                department_code=department_code,
                include_inactive=False,
                now=now,
            )
            ranked = self._rank_eligible_officers(
                workloads,
                category_code=category_code,
                subcategory_code=subcategory_code,
                location=location,
                default_assignee=default_assignee,
                exclude_ids=excluded,
            )
            if not ranked:
                return None
            candidate_id = ranked[0].officer.officer_id
            locked = await self._assignments.lock_officer(candidate_id)
            if locked is None or not locked.is_active or not locked.is_available:
                excluded.add(candidate_id)
                continue
            refreshed = await self._assignments.get_officer_workloads(
                department_code=department_code,
                include_inactive=False,
                now=now,
            )
            current = next(
                (item for item in refreshed if item.officer.officer_id == candidate_id),
                None,
            )
            if current is None or current.active_complaint_count >= locked.max_active_workload:
                excluded.add(candidate_id)
                continue
            return locked
        return None

    async def _create_pending_routing_recommendation(
        self,
        *,
        complaint: ComplaintRecord,
        failure_reason: str,
        decision: PolicyDecision | None,
        now: datetime,
    ) -> bool:
        if self._prediction_repo is None:
            return False
        sensitive = bool(decision.sensitive) if decision is not None else False
        risk = (
            RiskLevel.HIGH
            if sensitive or complaint.urgency == UrgencyLevel.URGENT
            else RiskLevel.MODERATE
        )
        rec = ProactiveRecommendationRecord(
            recommendation_id=uuid4(),
            recommendation_type=RecommendationType.SUPERVISOR_NOTIFICATION,
            target_type=RecommendationTargetType.COMPLAINT,
            target_id=complaint.complaint_id,
            complaint_id=complaint.complaint_id,
            department_code=None,
            risk_level=risk,
            title=f"Manual Department Routing Needed ({complaint.category_label})",
            reason=(
                f"Complaint {complaint.complaint_id} could not be mapped to an active "
                f"department ({failure_reason}). Review category mappings or assign manually."
            ),
            supporting_evidence={
                "category_code": complaint.category_code,
                "failure_reason": failure_reason,
                "requires_human_review": decision.requires_human_review if decision else True,
            },
            requires_human_authorization=True,
            status=RecommendationStatus.PENDING_REVIEW,
            source_component="assignment_engine",
            created_at=now,
            updated_at=now,
        )
        await self._prediction_repo.create_recommendation(rec)
        return True

    async def route_new_complaint(
        self,
        *,
        complaint: ComplaintRecord,
        decision: PolicyDecision,
        subcategory_code: str | None,
        requested_by_actor_id: str,
        request_id: str | None = None,
        now: datetime | None = None,
    ) -> AssignmentExecutionResult:
        """Deterministically resolve department and least-loaded officer inside transaction."""
        ts = (now or self._clock.now_utc()).astimezone(UTC)
        selected_dept_candidate = (
            decision.selected_department.department_code.strip().lower()
            if decision.selected_department is not None
            else None
        )
        dept_record = (
            await self._master_repo.get_department(selected_dept_candidate)
            if selected_dept_candidate is not None
            else None
        )

        failure_reason: str | None = None
        if selected_dept_candidate is None:
            failure_reason = (
                ";".join(decision.decision_reasons)
                if decision.decision_reasons
                else "no_active_department_mapping"
            )
        elif dept_record is None or not dept_record.is_active:
            failure_reason = "mapped_department_inactive_or_missing"

        async with self._inproc_lock:
            if failure_reason is not None or dept_record is None:
                updated = await self._complaints.assign_complaint(
                    complaint_id=complaint.complaint_id,
                    department_code=None,
                    officer_id=None,
                    new_status=complaint.status,
                    assigned_at=ts,
                    routing_status=RoutingStatus.PENDING_ROUTING,
                    routing_failure_reason=failure_reason,
                    expected_version=complaint.version,
                )
                history = await self._assignments.record_assignment(
                    ComplaintAssignmentRecord(
                        complaint_id=updated.complaint_id,
                        previous_department_code=complaint.assigned_department_code,
                        new_department_code=None,
                        previous_officer_id=complaint.assigned_officer_id,
                        new_officer_id=None,
                        assignment_source=AssignmentSource.UNASSIGNED_FALLBACK,
                        routing_status=RoutingStatus.PENDING_ROUTING,
                        reason=f"Placed in pending_routing queue: {failure_reason}",
                        actor_type=ActorType.SYSTEM,
                        actor_id="assignment_engine",
                        policy_decision_id=decision.decision_id,
                        idempotency_key=f"route:{updated.complaint_id}:v{complaint.version}",
                        metadata={
                            "category_code": updated.category_code,
                            "subcategory_code": subcategory_code,
                            "failure_reason": failure_reason,
                        },
                        created_at=ts,
                    )
                )
                await self._audit.record(
                    AuditEntry(
                        complaint_id=updated.complaint_id,
                        actor_type=ActorType.SYSTEM,
                        actor_id="assignment_engine",
                        action="complaint_routing_pending",
                        timestamp=ts,
                        reason=f"Manual department routing required: {failure_reason}",
                        request_id=request_id,
                        metadata={
                            "routing_status": RoutingStatus.PENDING_ROUTING.value,
                            "failure_reason": failure_reason,
                            "policy_decision_id": str(decision.decision_id),
                        },
                    )
                )
                rec_created = await self._create_pending_routing_recommendation(
                    complaint=updated,
                    failure_reason=failure_reason or "no_active_department_mapping",
                    decision=decision,
                    now=ts,
                )
                self._schedule_realtime(
                    event_type="complaint.unassigned",
                    complaint_id=updated.complaint_id,
                    department_code=None,
                    originating_channel=updated.originating_channel,
                    target_roles=(Role.SUPERVISOR, Role.ADMIN),
                    target_actor_ids=(updated.channel_user_ref,),
                    payload={
                        "complaint_id": updated.complaint_id,
                        "routing_status": RoutingStatus.PENDING_ROUTING.value,
                        "failure_reason": failure_reason,
                    },
                )
                return AssignmentExecutionResult(
                    complaint=updated,
                    assignment=history,
                    previous_department_code=complaint.assigned_department_code,
                    previous_officer_id=complaint.assigned_officer_id,
                    routing_recommendation_created=rec_created,
                )

            selected_officer = await self._select_and_lock_officer(
                department_code=dept_record.department_code,
                category_code=complaint.category_code,
                subcategory_code=subcategory_code,
                location=complaint.location,
                default_assignee=(
                    decision.selected_department.default_assignee
                    if decision.selected_department is not None
                    else None
                ),
                now=ts,
            )
            if selected_officer is not None:
                routing_status = RoutingStatus.ASSIGNED
                officer_id: str | None = selected_officer.officer_id
                route_reason = (
                    f"Deterministically routed to department '{dept_record.department_code}' and "
                    f"assigned least-loaded eligible officer '{officer_id}'."
                )
                audit_action = "complaint_auto_assigned"
                route_fail: str | None = None
            else:
                routing_status = RoutingStatus.AWAITING_OFFICER
                officer_id = None
                route_fail = "no_eligible_officer_available"
                route_reason = (
                    f"Routed to department '{dept_record.department_code}', but no eligible "
                    "officer is currently available below capacity."
                )
                audit_action = "complaint_routed_awaiting_officer"

            updated = await self._complaints.assign_complaint(
                complaint_id=complaint.complaint_id,
                department_code=dept_record.department_code,
                officer_id=officer_id,
                new_status=complaint.status,
                assigned_at=ts,
                routing_status=routing_status,
                routing_failure_reason=route_fail,
                expected_version=complaint.version,
            )
            history = await self._assignments.record_assignment(
                ComplaintAssignmentRecord(
                    complaint_id=updated.complaint_id,
                    previous_department_code=complaint.assigned_department_code,
                    new_department_code=dept_record.department_code,
                    previous_officer_id=complaint.assigned_officer_id,
                    new_officer_id=officer_id,
                    assignment_source=AssignmentSource.AUTOMATIC_POLICY,
                    routing_status=routing_status,
                    reason=route_reason,
                    actor_type=ActorType.SYSTEM,
                    actor_id="assignment_engine",
                    policy_decision_id=decision.decision_id,
                    idempotency_key=f"route:{updated.complaint_id}:v{complaint.version}",
                    metadata={
                        "department_code": dept_record.department_code,
                        "officer_id": officer_id,
                        "routing_status": routing_status.value,
                        "requested_by": requested_by_actor_id,
                    },
                    created_at=ts,
                )
            )
            await self._audit.record(
                AuditEntry(
                    complaint_id=updated.complaint_id,
                    actor_type=ActorType.SYSTEM,
                    actor_id="assignment_engine",
                    action=audit_action,
                    timestamp=ts,
                    reason=route_reason,
                    request_id=request_id,
                    metadata={
                        "department_code": dept_record.department_code,
                        "officer_id": officer_id,
                        "routing_status": routing_status.value,
                        "policy_decision_id": str(decision.decision_id),
                    },
                )
            )
            self._schedule_realtime(
                event_type="complaint.assigned",
                complaint_id=updated.complaint_id,
                department_code=dept_record.department_code,
                originating_channel=updated.originating_channel,
                target_roles=(Role.OFFICER, Role.SUPERVISOR, Role.ADMIN, Role.STUDENT),
                target_actor_ids=(updated.channel_user_ref,),
                payload={
                    "complaint_id": updated.complaint_id,
                    "department_code": dept_record.department_code,
                    "officer_id": officer_id,
                    "routing_status": routing_status.value,
                    "status": updated.status.value,
                },
            )
            return AssignmentExecutionResult(
                complaint=updated,
                assignment=history,
                previous_department_code=complaint.assigned_department_code,
                previous_officer_id=complaint.assigned_officer_id,
            )

    async def dispatch_post_commit_side_effects(
        self,
        result: AssignmentExecutionResult,
        *,
        request_id: str | None = None,
        notify_citizen_assigned: bool = True,
    ) -> None:
        """Send citizen, officer, supervisor notifications and department webhooks post-commit."""
        comp = result.complaint
        dept = comp.assigned_department_code
        officer = comp.assigned_officer_id
        ts_key = int(comp.updated_at.timestamp() * 1_000_000)

        if self._notifications is not None:
            if comp.routing_status == RoutingStatus.PENDING_ROUTING:
                await self._notifications.notify_event(
                    event_type=NotificationEventType.ESCALATION,
                    recipient_user_ref="supervisor:global",
                    originating_channel=Channel.WEB,
                    complaint_id=comp.complaint_id,
                    category_code=comp.category_code,
                    language=comp.language,
                    status_label="pending_routing",
                    detail_summary=(
                        f"Manual department routing needed ({comp.routing_failure_reason})."
                    ),
                    idempotency_prefix=f"sup_pending:{comp.complaint_id}:{ts_key}",
                    request_id=request_id,
                )
            else:
                if notify_citizen_assigned:
                    await self._notifications.notify_event(
                        event_type=NotificationEventType.COMPLAINT_ASSIGNED,
                        recipient_user_ref=comp.channel_user_ref,
                        originating_channel=comp.originating_channel,
                        complaint_id=comp.complaint_id,
                        category_code=comp.category_code,
                        language=comp.language,
                        status_label=comp.status.value,
                        department_code=dept,
                        idempotency_prefix=f"assign:{comp.complaint_id}:{dept}:{ts_key}",
                        request_id=request_id,
                    )
                if officer is not None:
                    await self._notifications.notify_event(
                        event_type=NotificationEventType.COMPLAINT_ASSIGNED,
                        recipient_user_ref=officer,
                        originating_channel=Channel.WEB,
                        complaint_id=comp.complaint_id,
                        category_code=comp.category_code,
                        language=comp.language,
                        status_label=comp.status.value,
                        department_code=dept,
                        detail_summary=(
                            f"Assigned {comp.complaint_id} ({comp.urgency.value}) "
                            f"to officer {officer}."
                        ),
                        idempotency_prefix=f"off_assign:{comp.complaint_id}:{officer}:{ts_key}",
                        request_id=request_id,
                    )
                elif comp.routing_status == RoutingStatus.AWAITING_OFFICER and dept is not None:
                    await self._notifications.notify_event(
                        event_type=NotificationEventType.ESCALATION,
                        recipient_user_ref=f"supervisor:{dept}",
                        originating_channel=Channel.WEB,
                        complaint_id=comp.complaint_id,
                        category_code=comp.category_code,
                        language=comp.language,
                        status_label="awaiting_officer",
                        department_code=dept,
                        detail_summary=(
                            f"Department {dept} has complaint {comp.complaint_id} "
                            "awaiting an eligible officer."
                        ),
                        idempotency_prefix=f"sup_await:{comp.complaint_id}:{dept}:{ts_key}",
                        request_id=request_id,
                    )

            if result.previous_officer_id is not None and result.previous_officer_id != officer:
                await self._notifications.notify_event(
                    event_type=NotificationEventType.STATUS_CHANGED,
                    recipient_user_ref=result.previous_officer_id,
                    originating_channel=Channel.WEB,
                    complaint_id=comp.complaint_id,
                    category_code=comp.category_code,
                    language=comp.language,
                    status_label="reassigned",
                    department_code=dept,
                    detail_summary=(
                        f"Complaint {comp.complaint_id} was reassigned away "
                        f"from {result.previous_officer_id}."
                    ),
                    idempotency_prefix=(
                        f"off_unassign:{comp.complaint_id}:{result.previous_officer_id}:{ts_key}"
                    ),
                    request_id=request_id,
                )

        if self._department_webhooks is not None and dept is not None:
            webhook_event = (
                "complaint.reclassified"
                if result.reclassified_from_category is not None
                else (
                    "complaint.routed"
                    if result.assignment.assignment_source == AssignmentSource.AUTOMATIC_POLICY
                    else "complaint.assigned"
                )
            )
            await self._department_webhooks.dispatch_complaint_event(
                complaint_id=comp.complaint_id,
                department_code=dept,
                event_type=webhook_event,
                complaint_status=comp.status.value,
                idempotency_key=f"deptwh:{comp.complaint_id}:assign:{dept}:{ts_key}",
                metadata={
                    "category_code": comp.category_code,
                    "urgency": comp.urgency.value,
                    "assigned_officer_id": officer,
                    "routing_status": comp.routing_status.value,
                },
            )

    def _enforce_staff_scope(
        self,
        actor: ActorContext,
        record: ComplaintRecord,
        decisions: tuple[PolicyDecision, ...],
    ) -> None:
        if actor.role == Role.ADMIN:
            return
        if actor.role not in {Role.OFFICER, Role.SUPERVISOR}:
            raise AuthorizationError("Staff privileges are required for assignment operations.")
        if not actor.department_code:
            return
        caller_dept = actor.department_code.strip().lower()
        assigned_dept = (
            record.assigned_department_code.strip().lower()
            if record.assigned_department_code
            else None
        )
        policy_dept = (
            decisions[-1].selected_department.department_code.strip().lower()
            if decisions and decisions[-1].selected_department is not None
            else None
        )
        effective_dept = assigned_dept or policy_dept
        if effective_dept is None or effective_dept != caller_dept:
            raise AuthorizationError(
                "Complaint belongs to a different department outside your assigned scope."
            )

    async def manual_assign(
        self,
        actor: ActorContext,
        *,
        complaint_id: str,
        department_code: str,
        officer_id: str | None = None,
        reason: str = "Manual complaint assignment.",
        internal_remark: str | None = None,
        expected_version: int | None = None,
        request_id: str | None = None,
    ) -> ComplaintRecord:
        """Manually assign or reassign complaint with strict RBAC, directory, and capacity locks."""
        if actor.role not in {Role.OFFICER, Role.SUPERVISOR, Role.ADMIN}:
            raise AuthorizationError("Only authorized staff may assign complaints.")
        cleaned = complaint_id.strip().upper()
        parse_complaint_id(cleaned)
        dept_norm = department_code.strip().lower()
        if not dept_norm:
            raise ValidationAppError("Department code is required.", code="invalid_department_code")
        clean_officer = officer_id.strip() if officer_id and officer_id.strip() else None

        existing = await self._complaints.get_by_id(cleaned)
        if existing is None:
            raise NotFoundError(f"Complaint '{cleaned}' was not found.")
        decs = (
            await self._policy_repo.list_decisions_for_complaint(cleaned, limit=10_000)
            if self._policy_repo is not None
            else ()
        )
        self._enforce_staff_scope(actor, existing, decs)

        if actor.role == Role.OFFICER:
            if actor.department_code:
                if actor.department_code.strip().lower() != dept_norm:
                    raise AuthorizationError(
                        "Officers cannot assign or transfer complaints outside their department."
                    )
                if existing.assigned_officer_id and existing.assigned_officer_id != actor.actor_id:
                    raise AuthorizationError(
                        "Only supervisors or administrators may reassign "
                        "another officer's complaint."
                    )
                if clean_officer is None or clean_officer != actor.actor_id:
                    raise AuthorizationError(
                        "Officers may only claim unassigned complaints for themselves."
                    )
            else:
                if (
                    existing.assigned_department_code is not None
                    or existing.assigned_officer_id is not None
                ):
                    raise AuthorizationError(
                        "Only supervisors or administrators may reassign already-routed complaints."
                    )
                if clean_officer is not None and clean_officer != actor.actor_id:
                    raise AuthorizationError(
                        "Officers may not assign complaints to other officers."
                    )
        elif (
            actor.role == Role.SUPERVISOR
            and actor.department_code
            and actor.department_code.strip().lower() != dept_norm
        ):
            raise AuthorizationError(
                "Supervisors cannot transfer complaints outside their authorized department."
            )

        if existing.status == ComplaintStatus.CLOSED:
            raise ConflictError("Closed complaints cannot be reassigned without reopening.")

        dept_rec = await self._master_repo.get_department(dept_norm)
        if dept_rec is not None and not dept_rec.is_active:
            raise ValidationAppError(
                f"Department '{dept_norm}' is inactive and cannot receive assignments.",
                code="inactive_department",
            )
        any_depts = await self._master_repo.list_departments(active_only=True, limit=1, offset=0)
        if any_depts and dept_rec is None:
            raise ValidationAppError(
                f"Department '{dept_norm}' does not exist in active directory.",
                code="unknown_department",
            )

        now = self._clock.now_utc()
        async with self._inproc_lock, self._tx.transaction():
            all_directory_officers = await self._assignments.list_officers(include_inactive=True)
            if clean_officer is not None:
                locked_officer = await self._assignments.lock_officer(clean_officer)
                if locked_officer is None:
                    if all_directory_officers:
                        raise ValidationAppError(
                            f"Officer '{clean_officer}' does not exist in officer directory.",
                            code="unknown_officer",
                        )
                else:
                    if not locked_officer.is_active:
                        raise ValidationAppError(
                            f"Officer '{clean_officer}' is inactive.",
                            code="inactive_officer",
                        )
                    if not locked_officer.is_available:
                        raise ValidationAppError(
                            f"Officer '{clean_officer}' is currently unavailable.",
                            code="unavailable_officer",
                        )
                    if locked_officer.department_code != dept_norm:
                        raise ValidationAppError(
                            f"Officer '{clean_officer}' belongs to "
                            f"'{locked_officer.department_code}', not '{dept_norm}'.",
                            code="officer_department_mismatch",
                        )
                    if existing.assigned_officer_id != clean_officer:
                        workloads = await self._assignments.get_officer_workloads(
                            department_code=dept_norm,
                            include_inactive=False,
                            now=now,
                        )
                        current_w = next(
                            (w for w in workloads if w.officer.officer_id == clean_officer),
                            None,
                        )
                        if (
                            current_w is not None
                            and current_w.active_complaint_count
                            >= locked_officer.max_active_workload
                        ):
                            raise ConflictError(
                                f"Officer '{clean_officer}' has reached max active workload "
                                f"({locked_officer.max_active_workload}).",
                                code="officer_at_capacity",
                            )

            target_status = (
                ComplaintStatus.UNDER_REVIEW
                if existing.status == ComplaintStatus.AWAITING_REVIEW
                else existing.status
            )
            routing_status = (
                RoutingStatus.ASSIGNED
                if clean_officer is not None
                else RoutingStatus.AWAITING_OFFICER
            )
            updated = await self._complaints.assign_complaint(
                complaint_id=cleaned,
                department_code=dept_norm,
                officer_id=clean_officer,
                new_status=target_status,
                assigned_at=now,
                routing_status=routing_status,
                routing_failure_reason=(
                    None if clean_officer is not None else "awaiting_officer_selection"
                ),
                expected_version=expected_version
                if expected_version is not None
                else existing.version,
            )
            source = (
                AssignmentSource.MANUAL_OFFICER
                if actor.role == Role.OFFICER
                else AssignmentSource.MANUAL_SUPERVISOR
            )
            action_name = (
                "complaint_reassigned"
                if existing.assigned_department_code is not None
                or existing.assigned_officer_id is not None
                else "complaint_assigned"
            )
            history = await self._assignments.record_assignment(
                ComplaintAssignmentRecord(
                    complaint_id=updated.complaint_id,
                    previous_department_code=existing.assigned_department_code,
                    new_department_code=dept_norm,
                    previous_officer_id=existing.assigned_officer_id,
                    new_officer_id=clean_officer,
                    assignment_source=source,
                    routing_status=routing_status,
                    reason=reason.strip() or "Complaint assigned manually.",
                    internal_remark=internal_remark.strip()
                    if internal_remark and internal_remark.strip()
                    else None,
                    actor_type=ActorType.USER,
                    actor_id=actor.actor_id,
                    metadata={
                        "department_code": dept_norm,
                        "officer_id": clean_officer,
                        "status": updated.status.value,
                        "version": updated.version,
                    },
                    created_at=now,
                )
            )
            await self._audit.record(
                AuditEntry(
                    complaint_id=updated.complaint_id,
                    actor_type=ActorType.USER,
                    actor_id=actor.actor_id,
                    action=action_name,
                    timestamp=now,
                    reason=reason.strip() or "Complaint assigned.",
                    request_id=request_id,
                    metadata={
                        "previous_department_code": existing.assigned_department_code,
                        "department_code": dept_norm,
                        "previous_officer_id": existing.assigned_officer_id,
                        "officer_id": clean_officer,
                        "routing_status": routing_status.value,
                        "status": updated.status.value,
                    },
                )
            )
            self._schedule_realtime(
                event_type="complaint.assigned",
                complaint_id=updated.complaint_id,
                department_code=dept_norm,
                originating_channel=updated.originating_channel,
                target_roles=(Role.OFFICER, Role.SUPERVISOR, Role.ADMIN, Role.STUDENT),
                target_actor_ids=(updated.channel_user_ref,),
                payload={
                    "complaint_id": updated.complaint_id,
                    "department_code": dept_norm,
                    "officer_id": clean_officer,
                    "routing_status": routing_status.value,
                    "status": updated.status.value,
                },
            )
            result = AssignmentExecutionResult(
                complaint=updated,
                assignment=history,
                previous_department_code=existing.assigned_department_code,
                previous_officer_id=existing.assigned_officer_id,
            )

        await self.dispatch_post_commit_side_effects(
            result,
            request_id=request_id,
            notify_citizen_assigned=True,
        )
        return result.complaint

    async def unassign_officer(
        self,
        actor: ActorContext,
        *,
        complaint_id: str,
        reason: str,
        internal_remark: str | None = None,
        expected_version: int | None = None,
        request_id: str | None = None,
    ) -> ComplaintRecord:
        """Remove officer assignment while preserving department ownership and history."""
        if actor.role not in {Role.SUPERVISOR, Role.ADMIN}:
            raise AuthorizationError("Only supervisors or administrators may unassign an officer.")
        cleaned = complaint_id.strip().upper()
        parse_complaint_id(cleaned)
        existing = await self._complaints.get_by_id(cleaned)
        if existing is None:
            raise NotFoundError(f"Complaint '{cleaned}' was not found.")
        decs = (
            await self._policy_repo.list_decisions_for_complaint(cleaned, limit=10_000)
            if self._policy_repo is not None
            else ()
        )
        self._enforce_staff_scope(actor, existing, decs)
        if existing.status == ComplaintStatus.CLOSED:
            raise ConflictError("Closed complaints cannot have their officer modified.")
        if not existing.assigned_department_code:
            raise ValidationAppError(
                "Complaint has no assigned department to return to awaiting_officer queue.",
                code="no_assigned_department",
            )
        if not reason or not reason.strip():
            raise ValidationAppError("Unassignment reason is required.", code="missing_reason")

        now = self._clock.now_utc()
        dept_code = existing.assigned_department_code
        async with self._inproc_lock, self._tx.transaction():
            updated = await self._complaints.assign_complaint(
                complaint_id=cleaned,
                department_code=dept_code,
                officer_id=None,
                new_status=existing.status,
                assigned_at=now,
                routing_status=RoutingStatus.AWAITING_OFFICER,
                routing_failure_reason="officer_unassigned",
                expected_version=expected_version
                if expected_version is not None
                else existing.version,
            )
            history = await self._assignments.record_assignment(
                ComplaintAssignmentRecord(
                    complaint_id=updated.complaint_id,
                    previous_department_code=dept_code,
                    new_department_code=dept_code,
                    previous_officer_id=existing.assigned_officer_id,
                    new_officer_id=None,
                    assignment_source=AssignmentSource.OFFICER_UNASSIGNED,
                    routing_status=RoutingStatus.AWAITING_OFFICER,
                    reason=reason.strip(),
                    internal_remark=internal_remark.strip()
                    if internal_remark and internal_remark.strip()
                    else None,
                    actor_type=ActorType.USER,
                    actor_id=actor.actor_id,
                    metadata={"version": updated.version},
                    created_at=now,
                )
            )
            await self._audit.record(
                AuditEntry(
                    complaint_id=updated.complaint_id,
                    actor_type=ActorType.USER,
                    actor_id=actor.actor_id,
                    action="officer_unassigned",
                    timestamp=now,
                    reason=reason.strip(),
                    request_id=request_id,
                    metadata={
                        "department_code": dept_code,
                        "previous_officer_id": existing.assigned_officer_id,
                        "routing_status": RoutingStatus.AWAITING_OFFICER.value,
                    },
                )
            )
            self._schedule_realtime(
                event_type="complaint.unassigned",
                complaint_id=updated.complaint_id,
                department_code=dept_code,
                originating_channel=updated.originating_channel,
                target_roles=(Role.OFFICER, Role.SUPERVISOR, Role.ADMIN),
                target_actor_ids=(updated.channel_user_ref,),
                payload={
                    "complaint_id": updated.complaint_id,
                    "department_code": dept_code,
                    "officer_id": None,
                    "routing_status": RoutingStatus.AWAITING_OFFICER.value,
                },
            )
            result = AssignmentExecutionResult(
                complaint=updated,
                assignment=history,
                previous_department_code=dept_code,
                previous_officer_id=existing.assigned_officer_id,
            )

        await self.dispatch_post_commit_side_effects(
            result,
            request_id=request_id,
            notify_citizen_assigned=False,
        )
        return result.complaint

    async def reclassify_category(
        self,
        actor: ActorContext,
        *,
        complaint_id: str,
        new_category_code: str,
        new_subcategory_code: str | None = None,
        reason: str,
        internal_remark: str | None = None,
        expected_version: int | None = None,
        request_id: str | None = None,
    ) -> ComplaintRecord:
        """Reclassify category via human review, re-evaluating deterministic policy and routing."""
        if actor.role not in {Role.SUPERVISOR, Role.ADMIN}:
            raise AuthorizationError(
                "Only supervisors or administrators may reclassify complaint categories."
            )
        cleaned = complaint_id.strip().upper()
        parse_complaint_id(cleaned)
        if not reason or not reason.strip():
            raise ValidationAppError("Reclassification reason is required.", code="missing_reason")

        existing = await self._complaints.get_by_id(cleaned)
        if existing is None:
            raise NotFoundError(f"Complaint '{cleaned}' was not found.")
        decs = (
            await self._policy_repo.list_decisions_for_complaint(cleaned, limit=10_000)
            if self._policy_repo is not None
            else ()
        )
        self._enforce_staff_scope(actor, existing, decs)
        if existing.status == ComplaintStatus.CLOSED:
            raise ConflictError("Closed complaints cannot be reclassified without reopening.")

        norm_cat = new_category_code.strip().lower()
        norm_sub = (
            new_subcategory_code.strip().lower()
            if new_subcategory_code and new_subcategory_code.strip()
            else None
        )
        cat_rules: Sequence[GrievanceCategoryRecord]
        if norm_sub is not None:
            rule = await self._master_repo.get_grievance_category(
                norm_cat, subcategory_code=norm_sub, active_only=True
            )
            cat_rules = (rule,) if rule is not None else ()
        else:
            cat_rules = await self._master_repo.list_by_category_code(norm_cat, active_only=True)
        if not cat_rules:
            raise ValidationAppError(
                f"Active grievance category '{norm_cat}' was not found.",
                code="invalid_category",
            )
        resolved_rule = cat_rules[0]
        new_label = resolved_rule.category_name

        now = self._clock.now_utc()
        masked_ref = mask_identifier(existing.channel_user_ref)

        async with self._inproc_lock, self._tx.transaction():
            decision: PolicyDecision | None = None
            target_dept_code: str | None = None
            default_assignee: str | None = None
            failure_reason: str | None = None

            if self._policy_service is not None:
                decision = await self._policy_service.evaluate(
                    PolicyEvaluationInput(
                        complaint_id=cleaned,
                        category_code=norm_cat,
                        subcategory_code=norm_sub,
                        classification_confidence=None,
                        requested_by_actor_id=actor.actor_id,
                        requested_by_actor_type=ActorType.USER,
                        protected_identity_ref=existing.channel_user_ref,
                    ),
                    request_id=request_id,
                )
                if decision.selected_department is not None:
                    target_dept_code = decision.selected_department.department_code
                    default_assignee = decision.selected_department.default_assignee
                else:
                    failure_reason = (
                        ";".join(decision.decision_reasons)
                        if decision.decision_reasons
                        else "no_active_department_mapping"
                    )

            dept_record = (
                await self._master_repo.get_department(target_dept_code)
                if target_dept_code is not None
                else None
            )
            if target_dept_code is not None and (dept_record is None or not dept_record.is_active):
                target_dept_code = None
                failure_reason = "mapped_department_inactive_or_missing"

            selected_officer_id: str | None = None
            routing_status = RoutingStatus.PENDING_ROUTING
            rec_created = False

            if target_dept_code is not None:
                # Keep current officer if department is unchanged and officer remains eligible.
                if (
                    existing.assigned_department_code == target_dept_code
                    and existing.assigned_officer_id is not None
                ):
                    curr_officer = await self._assignments.lock_officer(
                        existing.assigned_officer_id
                    )
                    if (
                        curr_officer is not None
                        and curr_officer.is_active
                        and curr_officer.is_available
                        and curr_officer.department_code == target_dept_code
                    ):
                        selected_officer_id = curr_officer.officer_id
                        routing_status = RoutingStatus.ASSIGNED

                if selected_officer_id is None:
                    chosen = await self._select_and_lock_officer(
                        department_code=target_dept_code,
                        category_code=norm_cat,
                        subcategory_code=norm_sub,
                        location=existing.location,
                        default_assignee=default_assignee,
                        now=now,
                    )
                    if chosen is not None:
                        selected_officer_id = chosen.officer_id
                        routing_status = RoutingStatus.ASSIGNED
                    else:
                        routing_status = RoutingStatus.AWAITING_OFFICER
                        failure_reason = "no_eligible_officer_available"
            else:
                rec_created = await self._create_pending_routing_recommendation(
                    complaint=existing.model_copy(
                        update={"category_code": norm_cat, "category_label": new_label}
                    ),
                    failure_reason=failure_reason or "no_active_department_mapping",
                    decision=decision,
                    now=now,
                )

            updated = await self._complaints.reclassify_complaint(
                complaint_id=cleaned,
                category_code=norm_cat,
                category_label=new_label,
                department_code=target_dept_code,
                officer_id=selected_officer_id,
                new_status=existing.status,
                routing_status=routing_status,
                routing_failure_reason=failure_reason,
                reclassified_at=now,
                expected_version=(
                    expected_version if expected_version is not None else existing.version
                ),
            )
            history = await self._assignments.record_assignment(
                ComplaintAssignmentRecord(
                    complaint_id=updated.complaint_id,
                    previous_department_code=existing.assigned_department_code,
                    new_department_code=target_dept_code,
                    previous_officer_id=existing.assigned_officer_id,
                    new_officer_id=selected_officer_id,
                    assignment_source=AssignmentSource.AUTOMATIC_RECLASSIFICATION,
                    routing_status=routing_status,
                    reason=reason.strip(),
                    internal_remark=(
                        internal_remark.strip()
                        if internal_remark and internal_remark.strip()
                        else None
                    ),
                    actor_type=ActorType.USER,
                    actor_id=actor.actor_id,
                    policy_decision_id=decision.decision_id if decision is not None else None,
                    metadata={
                        "old_category_code": existing.category_code,
                        "new_category_code": norm_cat,
                        "old_department_code": existing.assigned_department_code,
                        "new_department_code": target_dept_code,
                        "masked_reporter": masked_ref,
                    },
                    created_at=now,
                )
            )
            await self._audit.record(
                AuditEntry(
                    complaint_id=updated.complaint_id,
                    actor_type=ActorType.USER,
                    actor_id=actor.actor_id,
                    action="complaint_reclassified",
                    timestamp=now,
                    reason=reason.strip(),
                    request_id=request_id,
                    metadata={
                        "old_category_code": existing.category_code,
                        "new_category_code": norm_cat,
                        "old_department_code": existing.assigned_department_code,
                        "new_department_code": target_dept_code,
                        "previous_officer_id": existing.assigned_officer_id,
                        "officer_id": selected_officer_id,
                        "routing_status": routing_status.value,
                    },
                )
            )
            self._schedule_realtime(
                event_type="complaint.reclassified",
                complaint_id=updated.complaint_id,
                department_code=target_dept_code,
                originating_channel=updated.originating_channel,
                target_roles=(Role.OFFICER, Role.SUPERVISOR, Role.ADMIN, Role.STUDENT),
                target_actor_ids=(updated.channel_user_ref,),
                payload={
                    "complaint_id": updated.complaint_id,
                    "old_category_code": existing.category_code,
                    "category_code": norm_cat,
                    "department_code": target_dept_code,
                    "officer_id": selected_officer_id,
                    "routing_status": routing_status.value,
                },
            )
            result = AssignmentExecutionResult(
                complaint=updated,
                assignment=history,
                previous_department_code=existing.assigned_department_code,
                previous_officer_id=existing.assigned_officer_id,
                routing_recommendation_created=rec_created,
                reclassified_from_category=existing.category_code,
            )

        if self._notifications is not None:
            ts_key = int(result.complaint.updated_at.timestamp() * 1_000_000)
            await self._notifications.notify_event(
                event_type=NotificationEventType.STATUS_CHANGED,
                recipient_user_ref=result.complaint.channel_user_ref,
                originating_channel=result.complaint.originating_channel,
                complaint_id=result.complaint.complaint_id,
                category_code=result.complaint.category_code,
                language=result.complaint.language,
                status_label=f"reclassified:{result.complaint.category_code}",
                department_code=result.complaint.assigned_department_code,
                detail_summary=(
                    f"Complaint category updated to '{result.complaint.category_label}'."
                ),
                idempotency_prefix=f"reclass:{result.complaint.complaint_id}:{ts_key}",
                request_id=request_id,
            )

        await self.dispatch_post_commit_side_effects(
            result,
            request_id=request_id,
            notify_citizen_assigned=(
                result.complaint.assigned_department_code != result.previous_department_code
            ),
        )
        return result.complaint

    async def upsert_officer(
        self,
        actor: ActorContext,
        *,
        officer: DepartmentOfficerRecord,
        request_id: str | None = None,
    ) -> DepartmentOfficerRecord:
        """Admin-only creation or update of an officer directory entry."""
        if actor.role != Role.ADMIN:
            raise AuthorizationError("Only administrators may manage the officer directory.")
        dept = await self._master_repo.get_department(officer.department_code)
        if dept is None:
            raise ValidationAppError(
                f"Unknown department '{officer.department_code}'.",
                code="unknown_department_reference",
            )
        async with self._tx.transaction():
            stored = await self._assignments.upsert_officers((officer,))
            await self._audit.record(
                AuditEntry(
                    complaint_id=None,
                    actor_type=ActorType.USER,
                    actor_id=actor.actor_id,
                    action="officer_directory_updated",
                    timestamp=self._clock.now_utc(),
                    reason="Officer directory record created or updated.",
                    request_id=request_id,
                    metadata={
                        "officer_id": officer.officer_id,
                        "department_code": officer.department_code,
                        "is_active": officer.is_active,
                        "is_available": officer.is_available,
                        "max_active_workload": officer.max_active_workload,
                        "source_version": officer.source_version,
                    },
                )
            )
        return stored[0]

    async def import_officers_csv(
        self,
        actor: ActorContext,
        *,
        csv_text: str,
        request_id: str | None = None,
    ) -> OfficerImportSummary:
        """Idempotently import department officers from validated CSV."""
        if actor.role != Role.ADMIN:
            raise AuthorizationError("Only administrators may import officer directories.")
        now = self._clock.now_utc()
        records = parse_officers_csv(csv_text, now=now)
        for rec in records:
            dept = await self._master_repo.get_department(rec.department_code)
            if dept is None:
                raise ValidationAppError(
                    f"Officer '{rec.officer_id}' references unknown "
                    f"department '{rec.department_code}'.",
                    code="unknown_department_reference",
                )
        async with self._tx.transaction():
            stored = await self._assignments.upsert_officers(records)
            await self._audit.record(
                AuditEntry(
                    complaint_id=None,
                    actor_type=ActorType.USER,
                    actor_id=actor.actor_id,
                    action="officer_directory_imported",
                    timestamp=now,
                    reason="Officer directory imported idempotently from CSV.",
                    request_id=request_id,
                    metadata={
                        "officers_upserted": len(stored),
                        "source_version": stored[0].source_version if stored else "",
                    },
                )
            )
        return OfficerImportSummary(
            officers_upserted=len(stored),
            source_version=stored[0].source_version if stored else "synthetic-demo-v1",
            officer_ids=tuple(item.officer_id for item in stored),
        )

    async def list_officers_for_staff(
        self,
        actor: ActorContext,
        *,
        department_code: str | None = None,
        include_inactive: bool = False,
    ) -> tuple[DepartmentOfficerRecord, ...]:
        """List officer directory scoped cleanly to caller's department isolation boundary."""
        effective_dept = (
            department_code.strip().lower() if department_code and department_code.strip() else None
        )
        if actor.role in {Role.OFFICER, Role.SUPERVISOR} and actor.department_code:
            caller_dept = actor.department_code.strip().lower()
            if effective_dept is not None and effective_dept != caller_dept:
                raise AuthorizationError(
                    "Staff cannot list officers outside their assigned department."
                )
            effective_dept = caller_dept
        return await self._assignments.list_officers(
            department_code=effective_dept,
            include_inactive=include_inactive,
        )

    async def get_workloads_for_staff(
        self,
        actor: ActorContext,
        *,
        department_code: str | None = None,
        include_inactive: bool = False,
    ) -> tuple[tuple[OfficerWorkloadSummary, ...], tuple[DepartmentWorkloadSummary, ...]]:
        """Return RBAC-scoped live officer and department workload telemetry."""
        effective_dept = (
            department_code.strip().lower() if department_code and department_code.strip() else None
        )
        if actor.role in {Role.OFFICER, Role.SUPERVISOR} and actor.department_code:
            caller_dept = actor.department_code.strip().lower()
            if effective_dept is not None and effective_dept != caller_dept:
                raise AuthorizationError(
                    "Staff cannot query workload telemetry outside their assigned department."
                )
            effective_dept = caller_dept
        now = self._clock.now_utc()
        officer_workloads = await self._assignments.get_officer_workloads(
            department_code=effective_dept,
            include_inactive=include_inactive,
            now=now,
        )
        department_workloads = await self._assignments.get_department_workloads(
            department_code=effective_dept,
            now=now,
        )
        return officer_workloads, department_workloads

    async def list_assignment_history(
        self,
        actor: ActorContext,
        *,
        complaint_id: str,
    ) -> tuple[ComplaintAssignmentRecord, ...]:
        """List immutable assignment/routing audit entries for one scoped complaint."""
        cleaned = complaint_id.strip().upper()
        parse_complaint_id(cleaned)
        existing = await self._complaints.get_by_id(cleaned)
        if existing is None:
            raise NotFoundError(f"Complaint '{cleaned}' was not found.")
        decs = (
            await self._policy_repo.list_decisions_for_complaint(cleaned, limit=10_000)
            if self._policy_repo is not None
            else ()
        )
        self._enforce_staff_scope(actor, existing, decs)
        return await self._assignments.list_assignments_for_complaint(cleaned)
