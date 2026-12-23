"""Officer complaint management, citizen tracking, clarification, and dispute workflows."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from typing import Any
from uuid import uuid4

from app.core.errors import AuthorizationError, ConflictError, NotFoundError, ValidationAppError
from app.core.security import ActorContext, mask_identifier
from app.database.engine import NoOpTransactionManager, TransactionManager
from app.historical.services.duplicate_detection_service import DuplicateDetectionService
from app.historical.services.incident_service import IncidentService
from app.historical.services.retrieval_service import HistoricalRetrievalService
from app.interfaces.audit import AuditSink
from app.interfaces.clock import Clock
from app.interfaces.complaint import ComplaintRepository
from app.interfaces.historical import HistoricalRepository
from app.interfaces.master_data import MasterDataRepository
from app.interfaces.phase8 import CommunicationRepository
from app.interfaces.policy import PolicyRepository
from app.models.assignment import ComplaintAssignmentRecord
from app.models.audit import AuditEntry
from app.models.complaint import ComplaintRecord
from app.models.enums import (
    ActorType,
    Channel,
    CommunicationEntryType,
    CommunicationVisibility,
    ComplaintStatus,
    NotificationChannel,
    NotificationEventType,
    Role,
    RoutingStatus,
)
from app.models.ids import parse_complaint_id
from app.models.phase8 import ComplaintCommunicationRecord
from app.models.prediction import RiskLevel
from app.notifications.service import UnifiedNotificationService
from app.notifications.webhook_dispatcher import DepartmentWebhookDispatcher
from app.policy.models import PolicyDecision
from app.prediction.services.prioritization_service import PrioritizationService
from app.prediction.services.sla_prediction_service import SLAPredictionService
from app.realtime.broker import RealtimeEventBroker
from app.services.assignment_service import AssignmentEngineService


@dataclass(frozen=True, slots=True)
class OfficerDashboardSummary:
    """Live backend KPI metrics powering the unified officer & supervisor dashboard."""

    total_complaints: int
    open_complaints: int
    pending_complaints: int
    resolved_complaints: int
    overdue_complaints: int
    high_risk_complaints: int
    active_incidents: int
    awaiting_human_review: int
    pending_recommendations: int
    reopened_complaints: int
    computed_at: datetime


@dataclass(frozen=True, slots=True)
class StaffComplaintSummaryItem:
    """Officer queue row enriched with policy, incident, and SLA indicators."""

    record: ComplaintRecord
    masked_reporter_ref: str
    is_sensitive: bool
    requires_human_review: bool
    requires_identity_hiding: bool
    assigned_department_code: str | None
    assigned_officer_id: str | None
    incident_id: str | None
    sla_risk_level: str | None
    sla_breach_probability: float | None
    is_already_overdue: bool


@dataclass(frozen=True, slots=True)
class StaffComplaintDetail:
    """Comprehensive complaint workspace bundle for authorized officers/supervisors/admins."""

    record: ComplaintRecord
    masked_reporter_ref: str
    policy_decisions: tuple[PolicyDecision, ...]
    communications: tuple[ComplaintCommunicationRecord, ...]
    audit_entries: tuple[AuditEntry, ...]
    sla_prediction: Any
    historical_evidence: Any
    related_candidates: Any
    incidents: tuple[Any, ...]
    recommendations: tuple[Any, ...]
    assignment_history: tuple[ComplaintAssignmentRecord, ...] = ()


def _is_sensitive_or_review_protected(
    decisions: tuple[PolicyDecision, ...],
) -> tuple[bool, bool, bool]:
    if not decisions:
        return False, True, False
    # Monotonic across all recorded decisions: a later evaluation cannot downgrade sensitivity.
    return (
        any(bool(d.sensitive) for d in decisions),
        any(bool(d.requires_human_review) for d in decisions),
        any(bool(d.identity_hiding_required) for d in decisions),
    )


def _decision_department_code(decision: PolicyDecision | None) -> str | None:
    if decision is None or decision.selected_department is None:
        return None
    return decision.selected_department.department_code.strip().lower()


def _has_valid_citizen_confirmation(record: ComplaintRecord) -> bool:
    """Return True only when the latest proposed resolution was confirmed and not disputed."""
    if record.status == ComplaintStatus.REOPENED:
        return False
    if record.resolution_proposed_at is None or record.citizen_resolution_confirmed_at is None:
        return False
    if record.citizen_resolution_confirmed_at < record.resolution_proposed_at:
        return False
    return not (
        record.last_disputed_at is not None
        and record.citizen_resolution_confirmed_at < record.last_disputed_at
    )


class ComplaintWorkflowService:
    """Authoritative backend coordinator for officer actions and citizen tracking/disputes."""

    def __init__(
        self,
        *,
        complaint_repository: ComplaintRepository,
        communication_repository: CommunicationRepository,
        audit_sink: AuditSink,
        clock: Clock,
        policy_repository: PolicyRepository | None = None,
        master_data_repository: MasterDataRepository | None = None,
        historical_repository: HistoricalRepository | None = None,
        incident_service: IncidentService | None = None,
        duplicate_service: DuplicateDetectionService | None = None,
        retrieval_service: HistoricalRetrievalService | None = None,
        sla_service: SLAPredictionService | None = None,
        prioritization_service: PrioritizationService | None = None,
        notification_service: UnifiedNotificationService | None = None,
        realtime_broker: RealtimeEventBroker | None = None,
        transaction_manager: TransactionManager | None = None,
        department_webhook_dispatcher: DepartmentWebhookDispatcher | None = None,
        assignment_service: AssignmentEngineService | None = None,
    ) -> None:
        self._complaints = complaint_repository
        self._comms = communication_repository
        self._audit = audit_sink
        self._clock = clock
        self._policy_repo = policy_repository
        self._master_repo = master_data_repository
        self._historical_repo = historical_repository
        self._incident_service = incident_service
        self._duplicate_service = duplicate_service
        self._retrieval_service = retrieval_service
        self._sla_service = sla_service
        self._prioritization_service = prioritization_service
        self._notifications = notification_service
        self._realtime = realtime_broker
        self._tx = transaction_manager or NoOpTransactionManager()
        self._department_webhooks = department_webhook_dispatcher
        self._assignment_service = assignment_service

    def _schedule_realtime_post_commit(
        self,
        *,
        event_type: str,
        complaint_id: str | None = None,
        department_code: str | None = None,
        originating_channel: Channel | None = None,
        target_roles: tuple[Role, ...] = (),
        target_actor_ids: tuple[str, ...] = (),
        payload: dict[str, Any] | None = None,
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
                payload=payload or {},
            )

        self._tx.after_commit(_publish)

    def _enforce_staff_department_scope(
        self,
        actor: ActorContext,
        record: ComplaintRecord,
        *,
        decisions: tuple[PolicyDecision, ...] = (),
    ) -> None:
        """Enforce department isolation when caller (officer/supervisor) is department-scoped."""
        if actor.role == Role.ADMIN:
            return
        if actor.role not in {Role.OFFICER, Role.SUPERVISOR} or not actor.department_code:
            return
        caller_dept = actor.department_code.strip().lower()
        assigned_dept = (
            record.assigned_department_code.strip().lower()
            if record.assigned_department_code
            else None
        )
        policy_dept = _decision_department_code(decisions[-1]) if decisions else None
        effective_dept = assigned_dept or policy_dept
        if effective_dept is None or effective_dept != caller_dept:
            raise AuthorizationError(
                "Complaint belongs to a different department outside your assigned scope."
            )

    async def enforce_complaint_department_scope(
        self,
        actor: ActorContext,
        complaint_id: str,
    ) -> ComplaintRecord:
        """Public helper allowing routers/services to enforce complaint department isolation."""
        cleaned = complaint_id.strip().upper()
        parse_complaint_id(cleaned)
        record = await self._complaints.get_by_id(cleaned)
        if record is None:
            raise NotFoundError(f"Complaint '{cleaned}' was not found.")
        decs = (
            await self._policy_repo.list_decisions_for_complaint(cleaned, limit=10_000)
            if self._policy_repo is not None
            else ()
        )
        self._enforce_staff_department_scope(actor, record, decisions=decs)
        return record

    def _enforce_citizen_ownership(self, actor: ActorContext, record: ComplaintRecord) -> None:
        """Enforce strict citizen ownership check preserving channel and complaint binding."""
        expected_ref = (actor.channel_user_ref or actor.actor_id).strip()
        if record.channel_user_ref != expected_ref:
            raise AuthorizationError("You do not have permission to access this complaint.")
        if actor.channel and record.originating_channel.value != actor.channel.strip().lower():
            raise AuthorizationError("Complaint channel ownership mismatch.")
        if actor.scoped_complaint_id and record.complaint_id != actor.scoped_complaint_id:
            raise AuthorizationError("Session token is not authorized for this complaint.")

    async def get_dashboard_summary(self, actor: ActorContext) -> OfficerDashboardSummary:
        """Compute live operational dashboard counts scoped to the caller."""
        now = self._clock.now_utc()
        scoped_dept = (
            actor.department_code.strip().lower()
            if actor.role in {Role.OFFICER, Role.SUPERVISOR} and actor.department_code
            else None
        )
        all_records = await self._complaints.list_filtered(
            assigned_department_code=None,
            limit=1000 if scoped_dept is not None else 500,
            offset=0,
        )
        decisions_by_cid: dict[str, tuple[PolicyDecision, ...]] = {}
        if self._policy_repo is not None:
            for rec in all_records:
                decisions_by_cid[
                    rec.complaint_id
                ] = await self._policy_repo.list_decisions_for_complaint(
                    rec.complaint_id, limit=10_000
                )
        if scoped_dept is not None:
            records = tuple(
                rec
                for rec in all_records
                if (
                    (
                        rec.assigned_department_code
                        or (
                            _decision_department_code(decisions_by_cid[rec.complaint_id][-1])
                            if decisions_by_cid.get(rec.complaint_id)
                            else None
                        )
                    )
                    or ""
                ).lower()
                == scoped_dept
            )
        else:
            records = tuple(all_records)
        open_statuses = {
            ComplaintStatus.AWAITING_REVIEW,
            ComplaintStatus.UNDER_REVIEW,
            ComplaintStatus.CLARIFICATION_REQUESTED,
            ComplaintStatus.RESOLUTION_PROPOSED,
            ComplaintStatus.REOPENED,
        }
        resolved_statuses = {ComplaintStatus.RESOLVED, ComplaintStatus.CLOSED}

        total = len(records)
        open_count = sum(1 for r in records if r.status in open_statuses)
        pending_count = sum(
            1
            for r in records
            if r.status
            in {ComplaintStatus.AWAITING_REVIEW, ComplaintStatus.CLARIFICATION_REQUESTED}
        )
        resolved_count = sum(1 for r in records if r.status in resolved_statuses)
        reopened_count = sum(1 for r in records if r.status == ComplaintStatus.REOPENED)

        awaiting_human_review = 0
        for rec in records:
            if rec.status in open_statuses:
                decs = decisions_by_cid.get(rec.complaint_id, ())
                if decs and decs[0].requires_human_review:
                    awaiting_human_review += 1

        overdue_count = 0
        high_risk_count = 0
        if self._sla_service is not None:
            try:
                if scoped_dept is None:
                    active_recs = tuple(
                        rec
                        for rec in records
                        if rec.status
                        in {ComplaintStatus.AWAITING_REVIEW, ComplaintStatus.UNDER_REVIEW}
                    )
                    preds = await self._sla_service.predict_for_complaints_batch(
                        active_recs,
                        actor_id=actor.actor_id,
                        policy_decisions_by_cid=decisions_by_cid,
                        all_complaints_cache=all_records,
                    )
                else:
                    active_recs = tuple(rec for rec in records if rec.status in open_statuses)
                    preds = await self._sla_service.predict_for_complaints_batch(
                        active_recs,
                        actor_id=actor.actor_id,
                        policy_decisions_by_cid=decisions_by_cid,
                        all_complaints_cache=all_records,
                    )
                for pred in preds.values():
                    if pred.is_already_overdue:
                        overdue_count += 1
                    if pred.risk_level in {RiskLevel.HIGH, RiskLevel.CRITICAL}:
                        high_risk_count += 1
            except Exception:
                overdue_count = 0
                high_risk_count = 0

        active_incidents = 0
        if self._incident_service is not None:
            inc_list = await self._incident_service.list_incidents(limit=200, offset=0)
            if scoped_dept is None:
                active_incidents = sum(
                    1 for item in inc_list.items if item.status.value in {"open", "monitoring"}
                )
            else:
                scoped_ids = {r.complaint_id for r in records}
                for item in inc_list.items:
                    if item.status.value in {"open", "monitoring"} and self._historical_repo:
                        links = await self._historical_repo.list_incident_complaints(
                            item.incident_id
                        )
                        if any(comp.complaint_id in scoped_ids for _, comp in links):
                            active_incidents += 1

        pending_recs = 0
        if self._prioritization_service is not None:
            recs = await self._prioritization_service.list_recommendations(limit=200, offset=0)
            pending_recs = sum(
                1
                for r in recs
                if r.status.value == "pending_review"
                and (
                    scoped_dept is None
                    or (r.department_code and r.department_code.lower() == scoped_dept)
                )
            )

        return OfficerDashboardSummary(
            total_complaints=total,
            open_complaints=open_count,
            pending_complaints=pending_count,
            resolved_complaints=resolved_count,
            overdue_complaints=overdue_count,
            high_risk_complaints=high_risk_count,
            active_incidents=active_incidents,
            awaiting_human_review=awaiting_human_review,
            pending_recommendations=pending_recs,
            reopened_complaints=reopened_count,
            computed_at=now,
        )

    async def _list_incidents_for_complaint(self, complaint_id: str) -> tuple[Any, ...]:
        if self._historical_repo is None:
            return ()
        return tuple(await self._historical_repo.list_incidents_for_complaint(complaint_id))

    async def list_staff_complaints(
        self,
        actor: ActorContext,
        *,
        search: str | None = None,
        category_code: str | None = None,
        department_code: str | None = None,
        assigned_officer_id: str | None = None,
        routing_status: RoutingStatus | None = None,
        status: ComplaintStatus | None = None,
        urgency: str | None = None,
        originating_channel: Any = None,
        sla_state: str | None = None,
        requires_human_review: bool | None = None,
        incident_linked: bool | None = None,
        created_after: datetime | None = None,
        created_before: datetime | None = None,
        limit: int = 50,
        offset: int = 0,
    ) -> tuple[StaffComplaintSummaryItem, ...]:
        """List operational complaints with policy, incident, and SLA enrichment."""
        effective_dept = department_code
        if actor.role in {Role.OFFICER, Role.SUPERVISOR} and actor.department_code:
            if department_code and department_code.strip().lower() != actor.department_code.lower():
                raise AuthorizationError(
                    "Staff cannot query complaints outside their assigned department."
                )
            effective_dept = actor.department_code

        raw = await self._complaints.list_filtered(
            search=search,
            category_code=category_code,
            assigned_department_code=None,
            assigned_officer_id=assigned_officer_id,
            routing_status=routing_status,
            status=status,
            originating_channel=originating_channel,
            created_after=created_after,
            created_before=created_before,
            limit=max(limit + offset, 500),
            offset=0,
        )

        pre_items: list[tuple[ComplaintRecord, bool, bool, bool, str | None, str | None]] = []
        urg_filter = urgency.strip().lower() if urgency and urgency.strip() else None

        required_dept = effective_dept.strip().lower() if effective_dept else None
        decisions_by_cid: dict[str, tuple[PolicyDecision, ...]] = {}

        for rec in raw:
            if urg_filter is not None and rec.urgency.value != urg_filter:
                continue

            decs: tuple[PolicyDecision, ...] = (
                await self._policy_repo.list_decisions_for_complaint(rec.complaint_id, limit=10_000)
                if self._policy_repo is not None
                else ()
            )
            decisions_by_cid[rec.complaint_id] = decs
            is_sensitive, req_human, hide_id = _is_sensitive_or_review_protected(decs)
            if requires_human_review is not None and req_human != requires_human_review:
                continue

            assigned_dept = rec.assigned_department_code or (
                _decision_department_code(decs[-1]) if decs else None
            )
            if required_dept == "__unassigned__":
                if assigned_dept is not None:
                    continue
            elif required_dept is not None and (
                not assigned_dept or assigned_dept.lower() != required_dept
            ):
                continue

            incident_id_str: str | None = None
            linked = await self._list_incidents_for_complaint(rec.complaint_id)
            if linked:
                incident_id_str = str(linked[0].incident_id)
            if incident_linked is True and incident_id_str is None:
                continue
            if incident_linked is False and incident_id_str is not None:
                continue

            pre_items.append(
                (rec, is_sensitive, req_human, hide_id, assigned_dept, incident_id_str)
            )
            if not sla_state and len(pre_items) >= offset + limit:
                break

        target_slice = pre_items if sla_state else pre_items[offset : offset + limit]
        preds_by_cid: dict[str, Any] = {}
        if self._sla_service is not None and target_slice:
            try:
                preds_by_cid = await self._sla_service.predict_for_complaints_batch(
                    [entry[0] for entry in target_slice],
                    actor_id=actor.actor_id,
                    policy_decisions_by_cid=decisions_by_cid,
                    all_complaints_cache=raw,
                )
            except Exception:
                preds_by_cid = {}

        items: list[StaffComplaintSummaryItem] = []
        for rec, is_sensitive, req_human, hide_id, assigned_dept, incident_id_str in target_slice:
            pred = preds_by_cid.get(rec.complaint_id)
            sla_risk = pred.risk_level.value if pred is not None else None
            sla_prob = pred.sla_breach_probability if pred is not None else None
            overdue = pred.is_already_overdue if pred is not None else False

            if sla_state:
                norm_sla = sla_state.strip().lower()
                if norm_sla == "overdue" and not overdue:
                    continue
                if norm_sla == "high_risk" and sla_risk not in {
                    RiskLevel.HIGH.value,
                    RiskLevel.CRITICAL.value,
                }:
                    continue

            items.append(
                StaffComplaintSummaryItem(
                    record=rec,
                    masked_reporter_ref=mask_identifier(rec.channel_user_ref),
                    is_sensitive=is_sensitive,
                    requires_human_review=req_human,
                    requires_identity_hiding=hide_id,
                    assigned_department_code=assigned_dept,
                    assigned_officer_id=rec.assigned_officer_id,
                    incident_id=incident_id_str,
                    sla_risk_level=sla_risk,
                    sla_breach_probability=sla_prob,
                    is_already_overdue=overdue,
                )
            )

        return tuple(items[offset : offset + limit]) if sla_state else tuple(items)

    async def get_staff_complaint_detail(
        self,
        actor: ActorContext,
        complaint_id: str,
        *,
        include_rag: bool = True,
    ) -> StaffComplaintDetail:
        """Assemble full complaint operational context for authorized staff."""
        cleaned = complaint_id.strip().upper()
        parse_complaint_id(cleaned)
        record = await self._complaints.get_by_id(cleaned)
        if record is None:
            raise NotFoundError(f"Complaint '{cleaned}' was not found.")

        decs = (
            await self._policy_repo.list_decisions_for_complaint(cleaned, limit=10_000)
            if self._policy_repo is not None
            else ()
        )
        self._enforce_staff_department_scope(actor, record, decisions=decs)

        comms = tuple(await self._comms.list_for_complaint(cleaned, citizen_visible_only=False))
        audits = tuple(await self._audit.list_entries(complaint_id=cleaned))

        is_sensitive, _, _ = _is_sensitive_or_review_protected(decs)
        sla_pred = None
        if self._sla_service is not None:
            try:
                sla_pred = await self._sla_service.predict_for_complaint(
                    cleaned,
                    actor_id=actor.actor_id,
                    persist=False,
                )
            except Exception:
                sla_pred = None

        hist_evidence = None
        if include_rag and self._retrieval_service is not None:
            try:
                hist_evidence = await self._retrieval_service.retrieve_evidence(
                    query_text=record.description,
                    actor_id=actor.actor_id,
                    caller_department_code=(
                        actor.department_code
                        if actor.role in {Role.OFFICER, Role.SUPERVISOR}
                        else None
                    ),
                    category_code=record.category_code,
                    locality=record.location,
                    sensitive_mode=is_sensitive,
                    complaint_id=cleaned,
                )
            except Exception:
                hist_evidence = None

        related = None
        if self._duplicate_service is not None:
            try:
                related = await self._duplicate_service.get_related_candidates(cleaned)
            except Exception:
                related = None

        incidents = await self._list_incidents_for_complaint(cleaned)

        recs: tuple[Any, ...] = ()
        if self._prioritization_service is not None:
            all_recs = await self._prioritization_service.list_recommendations(limit=200, offset=0)
            recs = tuple(r for r in all_recs if r.complaint_id == cleaned)

        assignment_history: tuple[ComplaintAssignmentRecord, ...] = ()
        if self._assignment_service is not None:
            assignment_history = await self._assignment_service.list_assignment_history(
                actor, complaint_id=cleaned
            )

        return StaffComplaintDetail(
            record=record,
            masked_reporter_ref=mask_identifier(record.channel_user_ref),
            policy_decisions=decs,
            communications=comms,
            audit_entries=audits,
            sla_prediction=sla_pred,
            historical_evidence=hist_evidence,
            related_candidates=related,
            incidents=incidents,
            recommendations=recs,
            assignment_history=assignment_history,
        )

    async def assign_complaint(
        self,
        actor: ActorContext,
        *,
        complaint_id: str,
        department_code: str,
        officer_id: str | None = None,
        reason: str = "Officer assignment.",
        internal_remark: str | None = None,
        expected_version: int | None = None,
        request_id: str | None = None,
    ) -> ComplaintRecord:
        """Assign grievance to an authorized department/officer cleanly."""
        if self._assignment_service is not None:
            return await self._assignment_service.manual_assign(
                actor,
                complaint_id=complaint_id,
                department_code=department_code,
                officer_id=officer_id,
                reason=reason,
                internal_remark=internal_remark,
                expected_version=expected_version,
                request_id=request_id,
            )
        cleaned = complaint_id.strip().upper()
        parse_complaint_id(cleaned)
        record = await self._complaints.get_by_id(cleaned)
        if record is None:
            raise NotFoundError(f"Complaint '{cleaned}' was not found.")
        decs = (
            await self._policy_repo.list_decisions_for_complaint(cleaned, limit=10_000)
            if self._policy_repo is not None
            else ()
        )
        self._enforce_staff_department_scope(actor, record, decisions=decs)
        if record.status == ComplaintStatus.CLOSED:
            raise ConflictError("Closed complaints cannot be reassigned without reopening.")
        dept_norm = department_code.strip().lower()
        if not dept_norm:
            raise ValidationAppError("Department code is required.", code="invalid_department_code")
        if self._master_repo is not None:
            depts = await self._master_repo.list_departments(active_only=True, limit=500, offset=0)
            if depts and not any(d.department_code.lower() == dept_norm for d in depts):
                raise ValidationAppError(
                    f"Department '{dept_norm}' does not exist in active directory.",
                    code="unknown_department",
                )

        target_status = (
            ComplaintStatus.UNDER_REVIEW
            if record.status == ComplaintStatus.AWAITING_REVIEW
            else record.status
        )
        now = self._clock.now_utc()
        async with self._tx.transaction():
            updated = await self._complaints.assign_complaint(
                complaint_id=cleaned,
                department_code=dept_norm,
                officer_id=officer_id.strip() if officer_id and officer_id.strip() else None,
                new_status=target_status,
                assigned_at=now,
            )
            await self._audit.record(
                AuditEntry(
                    complaint_id=updated.complaint_id,
                    actor_type=ActorType.USER,
                    actor_id=actor.actor_id,
                    action="complaint_assigned",
                    timestamp=now,
                    reason=reason.strip() or "Complaint assigned.",
                    request_id=request_id,
                    metadata={
                        "department_code": dept_norm,
                        "officer_id": updated.assigned_officer_id,
                        "status": updated.status.value,
                    },
                )
            )

        if self._notifications is not None:
            await self._notifications.notify_event(
                event_type=NotificationEventType.COMPLAINT_ASSIGNED,
                recipient_user_ref=updated.channel_user_ref,
                originating_channel=updated.originating_channel,
                complaint_id=updated.complaint_id,
                category_code=updated.category_code,
                language=updated.language,
                status_label=updated.status.value,
                department_code=dept_norm,
                idempotency_prefix=(
                    f"assign:{updated.complaint_id}:{dept_norm}:{int(now.timestamp() * 1_000_000)}"
                ),
                request_id=request_id,
            )
        if self._realtime is not None:
            await self._realtime.publish(
                event_type="complaint.assigned",
                complaint_id=updated.complaint_id,
                department_code=dept_norm,
                originating_channel=updated.originating_channel,
                target_roles=(Role.OFFICER, Role.SUPERVISOR, Role.ADMIN, Role.STUDENT),
                target_actor_ids=(updated.channel_user_ref,),
                payload={
                    "complaint_id": updated.complaint_id,
                    "department_code": dept_norm,
                    "officer_id": updated.assigned_officer_id,
                    "status": updated.status.value,
                },
            )
        if self._department_webhooks is not None:
            await self._department_webhooks.dispatch_complaint_event(
                complaint_id=updated.complaint_id,
                department_code=dept_norm,
                event_type="complaint.assigned",
                complaint_status=updated.status.value,
                idempotency_key=(
                    f"deptwh:{updated.complaint_id}:assigned:{dept_norm}:"
                    f"{int(now.timestamp() * 1_000_000)}"
                ),
                metadata={
                    "category_code": updated.category_code,
                    "urgency": updated.urgency.value,
                    "assigned_officer_id": updated.assigned_officer_id,
                },
            )
        return updated

    async def change_status(
        self,
        actor: ActorContext,
        *,
        complaint_id: str,
        new_status: ComplaintStatus,
        reason: str,
        request_id: str | None = None,
    ) -> ComplaintRecord:
        """Transition grievance status while upholding sensitive-case human closure guards."""
        cleaned = complaint_id.strip().upper()
        parse_complaint_id(cleaned)
        record = await self._complaints.get_by_id(cleaned)
        if record is None:
            raise NotFoundError(f"Complaint '{cleaned}' was not found.")
        decs = (
            await self._policy_repo.list_decisions_for_complaint(cleaned, limit=10_000)
            if self._policy_repo is not None
            else ()
        )
        self._enforce_staff_department_scope(actor, record, decisions=decs)
        allowed_transitions: dict[ComplaintStatus, set[ComplaintStatus]] = {
            ComplaintStatus.AWAITING_REVIEW: {
                ComplaintStatus.UNDER_REVIEW,
                ComplaintStatus.CLARIFICATION_REQUESTED,
                ComplaintStatus.RESOLUTION_PROPOSED,
            },
            ComplaintStatus.UNDER_REVIEW: {
                ComplaintStatus.UNDER_REVIEW,
                ComplaintStatus.CLARIFICATION_REQUESTED,
                ComplaintStatus.RESOLUTION_PROPOSED,
                ComplaintStatus.RESOLVED,
                ComplaintStatus.CLOSED,
            },
            ComplaintStatus.CLARIFICATION_REQUESTED: {
                ComplaintStatus.UNDER_REVIEW,
                ComplaintStatus.CLARIFICATION_REQUESTED,
                ComplaintStatus.RESOLUTION_PROPOSED,
            },
            ComplaintStatus.RESOLUTION_PROPOSED: {
                ComplaintStatus.UNDER_REVIEW,
                ComplaintStatus.CLARIFICATION_REQUESTED,
                ComplaintStatus.RESOLUTION_PROPOSED,
            },
            ComplaintStatus.RESOLVED: {
                ComplaintStatus.RESOLVED,
                ComplaintStatus.CLOSED,
                ComplaintStatus.REOPENED,
            },
            ComplaintStatus.REOPENED: {
                ComplaintStatus.UNDER_REVIEW,
                ComplaintStatus.CLARIFICATION_REQUESTED,
                ComplaintStatus.RESOLUTION_PROPOSED,
                ComplaintStatus.REOPENED,
            },
            ComplaintStatus.CLOSED: {ComplaintStatus.REOPENED},
        }
        if record.status == ComplaintStatus.CLOSED and new_status != ComplaintStatus.REOPENED:
            raise ConflictError(
                "Closed complaints cannot be modified; reopen the grievance explicitly.",
                code="invalid_status_transition",
            )
        is_sensitive, req_human, _ = _is_sensitive_or_review_protected(decs)
        if (
            new_status in {ComplaintStatus.RESOLVED, ComplaintStatus.CLOSED}
            and (is_sensitive or req_human)
            and actor.role not in {Role.SUPERVISOR, Role.ADMIN}
        ):
            raise AuthorizationError(
                "Sensitive or mandatory human-review complaints require Supervisor or Admin "
                "sign-off to resolve or close."
            )
        if new_status in {
            ComplaintStatus.RESOLVED,
            ComplaintStatus.CLOSED,
        } and not _has_valid_citizen_confirmation(record):
            raise ConflictError(
                "Complaints cannot be resolved or closed without prior citizen resolution "
                "confirmation.",
                code="citizen_confirmation_required",
            )
        if new_status not in allowed_transitions.get(record.status, set()):
            raise ConflictError(
                f"Cannot transition complaint from '{record.status.value}' "
                f"to '{new_status.value}'.",
                code="invalid_status_transition",
            )
        effective_dept = record.assigned_department_code or (
            _decision_department_code(decs[0]) if decs else None
        )

        now = self._clock.now_utc()
        async with self._tx.transaction():
            updated = await self._complaints.update_status(
                complaint_id=cleaned,
                new_status=new_status,
                updated_at=now,
            )
            await self._audit.record(
                AuditEntry(
                    complaint_id=updated.complaint_id,
                    actor_type=ActorType.USER,
                    actor_id=actor.actor_id,
                    action="complaint_status_updated",
                    timestamp=now,
                    reason=reason.strip() or "Status updated by officer.",
                    request_id=request_id,
                    metadata={"status": updated.status.value},
                )
            )

        if self._notifications is not None:
            await self._notifications.notify_event(
                event_type=NotificationEventType.STATUS_CHANGED,
                recipient_user_ref=updated.channel_user_ref,
                originating_channel=updated.originating_channel,
                complaint_id=updated.complaint_id,
                category_code=updated.category_code,
                language=updated.language,
                status_label=updated.status.value,
                idempotency_prefix=(
                    f"stat:{updated.complaint_id}:{updated.status.value}:"
                    f"{int(now.timestamp() * 1_000_000)}"
                ),
                request_id=request_id,
            )
        if self._realtime is not None:
            await self._realtime.publish(
                event_type="complaint.status_changed",
                complaint_id=updated.complaint_id,
                department_code=effective_dept,
                originating_channel=updated.originating_channel,
                target_roles=(Role.OFFICER, Role.SUPERVISOR, Role.ADMIN, Role.STUDENT),
                target_actor_ids=(updated.channel_user_ref,),
                payload={
                    "complaint_id": updated.complaint_id,
                    "status": updated.status.value,
                    "department_code": effective_dept,
                },
            )
        if self._department_webhooks is not None and effective_dept is not None:
            await self._department_webhooks.dispatch_complaint_event(
                complaint_id=updated.complaint_id,
                department_code=effective_dept,
                event_type="complaint.status_changed",
                complaint_status=updated.status.value,
                idempotency_key=(
                    f"deptwh:{updated.complaint_id}:status:{updated.status.value}:"
                    f"{int(now.timestamp() * 1_000_000)}"
                ),
                metadata={"category_code": updated.category_code, "urgency": updated.urgency.value},
            )
        return updated

    async def add_internal_note(
        self,
        actor: ActorContext,
        *,
        complaint_id: str,
        body: str,
        request_id: str | None = None,
    ) -> ComplaintCommunicationRecord:
        """Append a staff-only internal note (never exposed to citizens)."""
        cleaned = complaint_id.strip().upper()
        parse_complaint_id(cleaned)
        record = await self._complaints.get_by_id(cleaned)
        if record is None:
            raise NotFoundError(f"Complaint '{cleaned}' was not found.")
        decs = (
            await self._policy_repo.list_decisions_for_complaint(cleaned, limit=10_000)
            if self._policy_repo is not None
            else ()
        )
        self._enforce_staff_department_scope(actor, record, decisions=decs)
        if record.status == ComplaintStatus.CLOSED:
            raise ConflictError(
                "Closed complaints cannot accept new internal notes.",
                code="complaint_closed",
            )

        now = self._clock.now_utc()
        entry = ComplaintCommunicationRecord(
            id=uuid4(),
            complaint_id=cleaned,
            entry_type=CommunicationEntryType.INTERNAL_NOTE,
            visibility=CommunicationVisibility.STAFF_ONLY,
            author_actor_type=ActorType.USER,
            author_actor_id=actor.actor_id,
            body=body.strip(),
            created_at=now,
        )
        async with self._tx.transaction():
            saved = await self._comms.add_entry(entry)
            await self._audit.record(
                AuditEntry(
                    complaint_id=cleaned,
                    actor_type=ActorType.USER,
                    actor_id=actor.actor_id,
                    action="internal_note_added",
                    timestamp=now,
                    reason="Staff internal review note recorded.",
                    request_id=request_id,
                    metadata={"communication_id": str(saved.id), "visibility": "staff_only"},
                )
            )
        return saved

    async def request_clarification(
        self,
        actor: ActorContext,
        *,
        complaint_id: str,
        question: str,
        request_id: str | None = None,
    ) -> ComplaintCommunicationRecord:
        """Request additional information from citizen and trigger notification."""
        cleaned = complaint_id.strip().upper()
        parse_complaint_id(cleaned)
        record = await self._complaints.get_by_id(cleaned)
        if record is None:
            raise NotFoundError(f"Complaint '{cleaned}' was not found.")
        decs = (
            await self._policy_repo.list_decisions_for_complaint(cleaned, limit=10_000)
            if self._policy_repo is not None
            else ()
        )
        self._enforce_staff_department_scope(actor, record, decisions=decs)
        if record.status == ComplaintStatus.CLOSED:
            raise ConflictError("Closed complaints cannot accept clarification requests.")

        now = self._clock.now_utc()
        entry = ComplaintCommunicationRecord(
            id=uuid4(),
            complaint_id=cleaned,
            entry_type=CommunicationEntryType.CLARIFICATION_REQUEST,
            visibility=CommunicationVisibility.CITIZEN_VISIBLE,
            author_actor_type=ActorType.USER,
            author_actor_id=actor.actor_id,
            body=question.strip(),
            created_at=now,
        )
        async with self._tx.transaction():
            saved = await self._comms.add_entry(entry)
            updated = await self._complaints.update_status(
                complaint_id=cleaned,
                new_status=ComplaintStatus.CLARIFICATION_REQUESTED,
                updated_at=now,
            )
            await self._audit.record(
                AuditEntry(
                    complaint_id=cleaned,
                    actor_type=ActorType.USER,
                    actor_id=actor.actor_id,
                    action="clarification_requested",
                    timestamp=now,
                    reason="Officer requested additional clarification from citizen.",
                    request_id=request_id,
                    metadata={"communication_id": str(saved.id)},
                )
            )
            effective_dept_req = updated.assigned_department_code or (
                _decision_department_code(decs[0]) if decs else None
            )
            self._schedule_realtime_post_commit(
                event_type="complaint.clarification_requested",
                complaint_id=updated.complaint_id,
                department_code=effective_dept_req,
                originating_channel=updated.originating_channel,
                target_roles=(Role.OFFICER, Role.SUPERVISOR, Role.ADMIN, Role.STUDENT),
                target_actor_ids=(updated.channel_user_ref,),
                payload={"complaint_id": updated.complaint_id, "status": updated.status.value},
            )

        if self._notifications is not None:
            await self._notifications.notify_event(
                event_type=NotificationEventType.CLARIFICATION_REQUESTED,
                recipient_user_ref=updated.channel_user_ref,
                originating_channel=updated.originating_channel,
                complaint_id=updated.complaint_id,
                category_code=updated.category_code,
                language=updated.language,
                status_label=updated.status.value,
                detail_summary=question.strip(),
                idempotency_prefix=f"clar_req:{updated.complaint_id}:{saved.id}",
                request_id=request_id,
            )
        return saved

    async def submit_citizen_clarification(
        self,
        actor: ActorContext,
        *,
        complaint_id: str,
        response_text: str,
        request_id: str | None = None,
    ) -> ComplaintRecord:
        """Allow owning citizen to respond to a clarification request securely."""
        cleaned = complaint_id.strip().upper()
        parse_complaint_id(cleaned)
        record = await self._complaints.get_by_id(cleaned)
        if record is None:
            raise NotFoundError(f"Complaint '{cleaned}' was not found.")
        self._enforce_citizen_ownership(actor, record)
        if record.status in {ComplaintStatus.CLOSED}:
            raise ConflictError("Closed complaints cannot accept new clarifications.")

        now = self._clock.now_utc()
        entry = ComplaintCommunicationRecord(
            id=uuid4(),
            complaint_id=cleaned,
            entry_type=CommunicationEntryType.CLARIFICATION_RESPONSE,
            visibility=CommunicationVisibility.CITIZEN_VISIBLE,
            author_actor_type=ActorType.USER,
            author_actor_id=f"{record.originating_channel.value}:{mask_identifier(record.channel_user_ref)}",
            body=response_text.strip(),
            created_at=now,
        )
        next_status = (
            ComplaintStatus.UNDER_REVIEW
            if record.status
            in {ComplaintStatus.CLARIFICATION_REQUESTED, ComplaintStatus.AWAITING_REVIEW}
            else record.status
        )
        async with self._tx.transaction():
            saved = await self._comms.add_entry(entry)
            updated = await self._complaints.update_status(
                complaint_id=cleaned,
                new_status=next_status,
                updated_at=now,
            )
            await self._audit.record(
                AuditEntry(
                    complaint_id=cleaned,
                    actor_type=ActorType.USER,
                    actor_id=f"{record.originating_channel.value}:{mask_identifier(record.channel_user_ref)}",
                    action="clarification_received",
                    timestamp=now,
                    reason="Citizen submitted clarification response.",
                    request_id=request_id,
                    metadata={"communication_id": str(saved.id), "status": updated.status.value},
                )
            )

        effective_dept = updated.assigned_department_code
        if effective_dept is None and self._policy_repo is not None:
            clar_decs = await self._policy_repo.list_decisions_for_complaint(cleaned, limit=10_000)
            effective_dept = _decision_department_code(clar_decs[0]) if clar_decs else None

        if self._notifications is not None:
            staff_recipient = updated.assigned_officer_id or "officer-queue"
            await self._notifications.notify_event(
                event_type=NotificationEventType.CLARIFICATION_RECEIVED,
                recipient_user_ref=staff_recipient,
                originating_channel=updated.originating_channel,
                complaint_id=updated.complaint_id,
                category_code=updated.category_code,
                language=updated.language,
                status_label=updated.status.value,
                department_code=effective_dept,
                idempotency_prefix=f"clar_rx:{updated.complaint_id}:{saved.id}",
                target_channels=(NotificationChannel.IN_APP,),
                request_id=request_id,
            )
        if self._realtime is not None:
            await self._realtime.publish(
                event_type="complaint.clarification_received",
                complaint_id=updated.complaint_id,
                department_code=effective_dept,
                originating_channel=updated.originating_channel,
                target_roles=(Role.OFFICER, Role.SUPERVISOR, Role.ADMIN, Role.STUDENT),
                target_actor_ids=(updated.channel_user_ref,),
                payload={"complaint_id": updated.complaint_id, "status": updated.status.value},
            )
        return updated

    async def propose_resolution(
        self,
        actor: ActorContext,
        *,
        complaint_id: str,
        resolution_summary: str,
        request_id: str | None = None,
    ) -> ComplaintRecord:
        """Officer proposes resolution for citizen review/confirmation (no automatic close)."""
        cleaned = complaint_id.strip().upper()
        parse_complaint_id(cleaned)
        record = await self._complaints.get_by_id(cleaned)
        if record is None:
            raise NotFoundError(f"Complaint '{cleaned}' was not found.")
        decs = (
            await self._policy_repo.list_decisions_for_complaint(cleaned, limit=10_000)
            if self._policy_repo is not None
            else ()
        )
        self._enforce_staff_department_scope(actor, record, decisions=decs)
        if record.status == ComplaintStatus.CLOSED:
            raise ConflictError("Closed complaints cannot accept new resolution proposals.")

        now = self._clock.now_utc()
        summary_clean = resolution_summary.strip()
        async with self._tx.transaction():
            updated = await self._complaints.propose_resolution(
                complaint_id=cleaned,
                resolution_summary=summary_clean,
                proposed_by=actor.actor_id,
                proposed_at=now,
            )
            await self._comms.add_entry(
                ComplaintCommunicationRecord(
                    id=uuid4(),
                    complaint_id=cleaned,
                    entry_type=CommunicationEntryType.RESOLUTION_PROPOSAL,
                    visibility=CommunicationVisibility.CITIZEN_VISIBLE,
                    author_actor_type=ActorType.USER,
                    author_actor_id=actor.actor_id,
                    body=summary_clean,
                    created_at=now,
                )
            )
            await self._audit.record(
                AuditEntry(
                    complaint_id=cleaned,
                    actor_type=ActorType.USER,
                    actor_id=actor.actor_id,
                    action="resolution_proposed",
                    timestamp=now,
                    reason="Officer proposed grievance resolution pending confirmation.",
                    request_id=request_id,
                    metadata={"status": updated.status.value},
                )
            )

        if self._notifications is not None:
            await self._notifications.notify_event(
                event_type=NotificationEventType.RESOLUTION_PROPOSED,
                recipient_user_ref=updated.channel_user_ref,
                originating_channel=updated.originating_channel,
                complaint_id=updated.complaint_id,
                category_code=updated.category_code,
                language=updated.language,
                status_label=updated.status.value,
                detail_summary=summary_clean,
                idempotency_prefix=(
                    f"res_prop:{updated.complaint_id}:{int(now.timestamp() * 1_000_000)}"
                ),
                request_id=request_id,
            )
        if self._realtime is not None:
            effective_dept_pr = updated.assigned_department_code or (
                _decision_department_code(decs[0]) if decs else None
            )
            await self._realtime.publish(
                event_type="complaint.resolution_proposed",
                complaint_id=updated.complaint_id,
                department_code=effective_dept_pr,
                originating_channel=updated.originating_channel,
                target_roles=(Role.OFFICER, Role.SUPERVISOR, Role.ADMIN, Role.STUDENT),
                target_actor_ids=(updated.channel_user_ref,),
                payload={"complaint_id": updated.complaint_id, "status": updated.status.value},
            )
        if self._department_webhooks is not None:
            eff_pr = updated.assigned_department_code or (
                _decision_department_code(decs[0]) if decs else None
            )
            if eff_pr is not None:
                await self._department_webhooks.dispatch_complaint_event(
                    complaint_id=updated.complaint_id,
                    department_code=eff_pr,
                    event_type="complaint.resolution_proposed",
                    complaint_status=updated.status.value,
                    idempotency_key=(
                        f"deptwh:{updated.complaint_id}:res_proposed:"
                        f"{int(now.timestamp() * 1_000_000)}"
                    ),
                    metadata={
                        "category_code": updated.category_code,
                        "urgency": updated.urgency.value,
                    },
                )
        return updated

    async def citizen_confirm_resolution(
        self,
        actor: ActorContext,
        *,
        complaint_id: str,
        request_id: str | None = None,
    ) -> ComplaintRecord:
        """Confirm proposed resolution respecting ownership and sensitive-case final sign-off."""
        cleaned = complaint_id.strip().upper()
        parse_complaint_id(cleaned)
        record = await self._complaints.get_by_id(cleaned)
        if record is None:
            raise NotFoundError(f"Complaint '{cleaned}' was not found.")
        self._enforce_citizen_ownership(actor, record)
        if record.status != ComplaintStatus.RESOLUTION_PROPOSED:
            raise ConflictError(
                "Resolution confirmation is only valid when resolution is proposed."
            )

        decs = (
            await self._policy_repo.list_decisions_for_complaint(cleaned, limit=10_000)
            if self._policy_repo is not None
            else ()
        )
        is_sensitive, req_human, _ = _is_sensitive_or_review_protected(decs)
        # Sensitive and mandatory human-review cases remain under_review until supervisor sign-off.
        requires_supervisor_signoff = is_sensitive or req_human
        next_status = (
            ComplaintStatus.UNDER_REVIEW
            if requires_supervisor_signoff
            else ComplaintStatus.RESOLVED
        )

        now = self._clock.now_utc()
        masked = f"{record.originating_channel.value}:{mask_identifier(record.channel_user_ref)}"
        async with self._tx.transaction():
            updated = await self._complaints.confirm_resolution(
                complaint_id=cleaned,
                new_status=next_status,
                confirmed_at=now,
            )
            await self._audit.record(
                AuditEntry(
                    complaint_id=cleaned,
                    actor_type=ActorType.USER,
                    actor_id=masked,
                    action="resolution_confirmed",
                    timestamp=now,
                    reason=(
                        "Citizen confirmed resolution; awaiting supervisor final sign-off "
                        "per policy human-review guard."
                        if requires_supervisor_signoff
                        else "Citizen confirmed proposed resolution."
                    ),
                    request_id=request_id,
                    metadata={
                        "status": updated.status.value,
                        "is_sensitive": is_sensitive,
                        "requires_human_review": req_human,
                    },
                )
            )

        if self._notifications is not None:
            await self._notifications.notify_event(
                event_type=NotificationEventType.RESOLUTION_CONFIRMED,
                recipient_user_ref=updated.channel_user_ref,
                originating_channel=updated.originating_channel,
                complaint_id=updated.complaint_id,
                category_code=updated.category_code,
                language=updated.language,
                status_label=updated.status.value,
                idempotency_prefix=(
                    f"res_conf:{updated.complaint_id}:{int(now.timestamp() * 1_000_000)}"
                ),
                request_id=request_id,
            )
        if self._realtime is not None:
            effective_dept_rc = updated.assigned_department_code or (
                _decision_department_code(decs[0]) if decs else None
            )
            await self._realtime.publish(
                event_type="complaint.resolution_confirmed",
                complaint_id=updated.complaint_id,
                department_code=effective_dept_rc,
                originating_channel=updated.originating_channel,
                target_roles=(Role.OFFICER, Role.SUPERVISOR, Role.ADMIN, Role.STUDENT),
                target_actor_ids=(updated.channel_user_ref,),
                payload={"complaint_id": updated.complaint_id, "status": updated.status.value},
            )
        if self._department_webhooks is not None:
            eff_pr = updated.assigned_department_code or (
                _decision_department_code(decs[0]) if decs else None
            )
            if eff_pr is not None:
                await self._department_webhooks.dispatch_complaint_event(
                    complaint_id=updated.complaint_id,
                    department_code=eff_pr,
                    event_type="complaint.resolution_proposed",
                    complaint_status=updated.status.value,
                    idempotency_key=(
                        f"deptwh:{updated.complaint_id}:res_proposed:"
                        f"{int(now.timestamp() * 1_000_000)}"
                    ),
                    metadata={
                        "category_code": updated.category_code,
                        "urgency": updated.urgency.value,
                    },
                )
        return updated

    async def citizen_dispute_resolution(
        self,
        actor: ActorContext,
        *,
        complaint_id: str,
        reason: str,
        request_id: str | None = None,
    ) -> ComplaintRecord:
        """Dispute proposed or resolved outcome and reopen the grievance atomically."""
        cleaned = complaint_id.strip().upper()
        parse_complaint_id(cleaned)
        record = await self._complaints.get_by_id(cleaned)
        if record is None:
            raise NotFoundError(f"Complaint '{cleaned}' was not found.")
        self._enforce_citizen_ownership(actor, record)
        if record.status not in {ComplaintStatus.RESOLUTION_PROPOSED, ComplaintStatus.RESOLVED}:
            raise ConflictError(
                "Only grievances with a proposed or resolved outcome can be disputed."
            )

        reason_clean = reason.strip()
        if len(reason_clean) < 5:
            raise ValidationAppError(
                "Dispute reason must be at least 5 characters.",
                code="invalid_dispute_reason",
            )

        now = self._clock.now_utc()
        masked = f"{record.originating_channel.value}:{mask_identifier(record.channel_user_ref)}"
        async with self._tx.transaction():
            updated = await self._complaints.dispute_resolution(
                complaint_id=cleaned,
                reason=reason_clean,
                disputed_at=now,
            )
            await self._comms.add_entry(
                ComplaintCommunicationRecord(
                    id=uuid4(),
                    complaint_id=cleaned,
                    entry_type=CommunicationEntryType.RESOLUTION_DISPUTE,
                    visibility=CommunicationVisibility.CITIZEN_VISIBLE,
                    author_actor_type=ActorType.USER,
                    author_actor_id=masked,
                    body=reason_clean,
                    created_at=now,
                )
            )
            await self._audit.record(
                AuditEntry(
                    complaint_id=cleaned,
                    actor_type=ActorType.USER,
                    actor_id=masked,
                    action="resolution_disputed",
                    timestamp=now,
                    reason=reason_clean,
                    request_id=request_id,
                    metadata={
                        "dispute_count": updated.dispute_count,
                        "reopened_status": updated.status.value,
                    },
                )
            )
            await self._audit.record(
                AuditEntry(
                    complaint_id=cleaned,
                    actor_type=ActorType.SYSTEM,
                    actor_id="complaint_workflow_service",
                    action="complaint_reopened",
                    timestamp=now,
                    reason="Complaint reopened automatically upon citizen resolution dispute.",
                    request_id=request_id,
                    metadata={"dispute_count": updated.dispute_count},
                )
            )

        if self._notifications is not None:
            await self._notifications.notify_event(
                event_type=NotificationEventType.COMPLAINT_REOPENED,
                recipient_user_ref=updated.channel_user_ref,
                originating_channel=updated.originating_channel,
                complaint_id=updated.complaint_id,
                category_code=updated.category_code,
                language=updated.language,
                status_label=updated.status.value,
                idempotency_prefix=f"reopen:{updated.complaint_id}:{updated.dispute_count}",
                request_id=request_id,
            )
        if self._realtime is not None:
            await self._realtime.publish(
                event_type="complaint.reopened",
                complaint_id=updated.complaint_id,
                department_code=updated.assigned_department_code,
                target_roles=(Role.OFFICER, Role.SUPERVISOR, Role.ADMIN, Role.STUDENT),
                target_actor_ids=(updated.channel_user_ref,),
                payload={
                    "complaint_id": updated.complaint_id,
                    "status": updated.status.value,
                    "dispute_count": updated.dispute_count,
                },
            )
        return updated

    async def escalate_complaint(
        self,
        actor: ActorContext,
        *,
        complaint_id: str,
        reason: str,
        request_id: str | None = None,
    ) -> ComplaintCommunicationRecord:
        """Record an authorized officer/supervisor escalation with audit and alert."""
        cleaned = complaint_id.strip().upper()
        parse_complaint_id(cleaned)
        record = await self._complaints.get_by_id(cleaned)
        if record is None:
            raise NotFoundError(f"Complaint '{cleaned}' was not found.")
        decs = (
            await self._policy_repo.list_decisions_for_complaint(cleaned, limit=10_000)
            if self._policy_repo is not None
            else ()
        )
        self._enforce_staff_department_scope(actor, record, decisions=decs)
        if record.status == ComplaintStatus.CLOSED:
            raise ConflictError(
                "Closed complaints cannot be escalated.",
                code="complaint_closed",
            )
        effective_dept = record.assigned_department_code or (
            _decision_department_code(decs[0]) if decs else None
        )

        now = self._clock.now_utc()
        entry = ComplaintCommunicationRecord(
            id=uuid4(),
            complaint_id=cleaned,
            entry_type=CommunicationEntryType.ESCALATION_NOTE,
            visibility=CommunicationVisibility.STAFF_ONLY,
            author_actor_type=ActorType.USER,
            author_actor_id=actor.actor_id,
            body=reason.strip(),
            created_at=now,
        )
        async with self._tx.transaction():
            saved = await self._comms.add_entry(entry)
            await self._audit.record(
                AuditEntry(
                    complaint_id=cleaned,
                    actor_type=ActorType.USER,
                    actor_id=actor.actor_id,
                    action="complaint_escalated",
                    timestamp=now,
                    reason=reason.strip(),
                    request_id=request_id,
                    metadata={"communication_id": str(saved.id)},
                )
            )
        if self._notifications is not None:
            await self._notifications.notify_event(
                event_type=NotificationEventType.ESCALATION,
                recipient_user_ref="supervisor-queue",
                originating_channel=record.originating_channel,
                complaint_id=cleaned,
                category_code=record.category_code,
                language=record.language,
                status_label=record.status.value,
                department_code=effective_dept,
                idempotency_prefix=f"esc:{cleaned}:{saved.id}",
                target_channels=(NotificationChannel.IN_APP,),
                force_sensitive_redaction=True,
                request_id=request_id,
            )
        if self._realtime is not None:
            await self._realtime.publish(
                event_type="complaint.escalated",
                complaint_id=cleaned,
                department_code=effective_dept,
                originating_channel=record.originating_channel,
                target_roles=(Role.SUPERVISOR, Role.ADMIN),
                payload={"complaint_id": cleaned, "status": record.status.value},
            )
        if self._department_webhooks is not None and effective_dept is not None:
            await self._department_webhooks.dispatch_complaint_event(
                complaint_id=cleaned,
                department_code=effective_dept,
                event_type="complaint.escalated",
                complaint_status=record.status.value,
                idempotency_key=f"deptwh:{cleaned}:escalated:{saved.id}",
                metadata={"category_code": record.category_code, "urgency": record.urgency.value},
            )
        return saved

    async def list_citizen_complaints(
        self,
        actor: ActorContext,
        *,
        limit: int = 50,
        offset: int = 0,
    ) -> tuple[ComplaintRecord, ...]:
        """List complaints owned exclusively by the authenticated citizen."""
        target_ref = (actor.channel_user_ref or actor.actor_id).strip()
        if actor.channel:
            from app.models.enums import Channel

            ch = Channel(actor.channel.strip().lower())
            rows = tuple(
                await self._complaints.list_by_channel_user(
                    originating_channel=ch,
                    channel_user_ref=target_ref,
                    limit=limit,
                    offset=offset,
                )
            )
            if actor.scoped_complaint_id:
                return tuple(r for r in rows if r.complaint_id == actor.scoped_complaint_id)
            return rows
        all_matches: list[ComplaintRecord] = []
        from app.models.enums import Channel

        for ch in Channel:
            channel_rows = await self._complaints.list_by_channel_user(
                originating_channel=ch,
                channel_user_ref=target_ref,
                limit=limit,
                offset=0,
            )
            all_matches.extend(channel_rows)
        if actor.scoped_complaint_id:
            all_matches = [r for r in all_matches if r.complaint_id == actor.scoped_complaint_id]
        all_matches.sort(key=lambda item: item.created_at, reverse=True)
        return tuple(all_matches[offset : offset + limit])

    async def get_citizen_complaint_detail(
        self,
        actor: ActorContext,
        complaint_id: str,
    ) -> tuple[ComplaintRecord, tuple[ComplaintCommunicationRecord, ...]]:
        """Retrieve strictly owned complaint record plus citizen_visible updates ONLY."""
        cleaned = complaint_id.strip().upper()
        parse_complaint_id(cleaned)
        record = await self._complaints.get_by_id(cleaned)
        if record is None:
            raise NotFoundError(f"Complaint '{cleaned}' was not found.")
        self._enforce_citizen_ownership(actor, record)
        visible_comms = tuple(
            await self._comms.list_for_complaint(cleaned, citizen_visible_only=True)
        )
        return record, visible_comms
