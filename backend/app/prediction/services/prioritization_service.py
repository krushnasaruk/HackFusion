"""Deterministic proactive prioritization & human-authorized escalation recommendations."""

from __future__ import annotations

import logging
from datetime import datetime
from typing import Literal
from uuid import UUID, uuid4

from app.core.config import Settings
from app.core.errors import AuthorizationError, NotFoundError
from app.core.logging import APP_LOGGER_NAME
from app.core.security import mask_identifier
from app.database.engine import NoOpTransactionManager, TransactionManager
from app.interfaces.audit import AuditSink
from app.interfaces.clock import Clock
from app.interfaces.historical import HistoricalRepository
from app.interfaces.prediction import PredictionRepository
from app.models.audit import AuditEntry
from app.models.complaint import ComplaintRecord
from app.models.enums import ActorType, ComplaintStatus, Role
from app.models.prediction import (
    PredictionStatus,
    ProactiveRecommendationRecord,
    RecommendationStatus,
    RecommendationTargetType,
    RecommendationType,
    RiskLevel,
)
from app.prediction.features.extractor import SYNTHETIC_CATEGORY_DEPARTMENT
from app.prediction.services.recurrence_prediction_service import RecurrencePredictionService
from app.prediction.services.sla_prediction_service import SLAPredictionService

_prio_logger = logging.getLogger(f"{APP_LOGGER_NAME}.prediction.prioritization")

PRIORITIZATION_COMPONENT_ID = "proactive_prioritization_engine"


class PrioritizationService:
    """Evaluates deterministic escalation rules cleanly without executing privileged mutations."""

    def __init__(
        self,
        *,
        prediction_repo: PredictionRepository,
        historical_repo: HistoricalRepository,
        sla_service: SLAPredictionService,
        recurrence_service: RecurrencePredictionService,
        audit_sink: AuditSink,
        clock: Clock,
        settings: Settings,
        transaction_manager: TransactionManager | None = None,
    ) -> None:
        self._pred_repo = prediction_repo
        self._hist_repo = historical_repo
        self._sla_service = sla_service
        self._recurrence_service = recurrence_service
        self._audit_sink = audit_sink
        self._clock = clock
        self._settings = settings
        self._tx = (
            transaction_manager if transaction_manager is not None else NoOpTransactionManager()
        )

    async def _emit_if_new(
        self,
        candidate: ProactiveRecommendationRecord,
        *,
        request_id: str | None,
    ) -> tuple[ProactiveRecommendationRecord, bool]:
        existing = await self._pred_repo.find_pending_recommendation(
            recommendation_type=candidate.recommendation_type.value,
            target_type=candidate.target_type,
            target_id=candidate.target_id,
        )
        if existing is not None:
            return existing, False

        saved = await self._pred_repo.create_recommendation(candidate)
        await self._audit_sink.record(
            AuditEntry(
                complaint_id=saved.complaint_id,
                actor_type=ActorType.AI_SYSTEM,
                actor_id=f"ai_system:{PRIORITIZATION_COMPONENT_ID}",
                action="proactive_recommendation_created",
                timestamp=saved.created_at,
                component_id=PRIORITIZATION_COMPONENT_ID,
                reason=saved.reason,
                request_id=request_id,
                metadata={
                    "recommendation_id": str(saved.recommendation_id),
                    "recommendation_type": saved.recommendation_type.value,
                    "target_type": saved.target_type.value,
                    "target_id": saved.target_id,
                    "risk_level": saved.risk_level.value,
                    "requires_human_authorization": True,
                },
            )
        )
        return saved, True

    async def _evaluate_complaint_rules(
        self,
        complaint: ComplaintRecord,
        *,
        actor_id: str,
        now: datetime,
        request_id: str | None,
    ) -> list[ProactiveRecommendationRecord]:
        created_or_existing: list[ProactiveRecommendationRecord] = []
        cid = complaint.complaint_id
        pred = await self._sla_service.predict_for_complaint(
            cid,
            actor_id=actor_id,
            persist=False,
            request_id=request_id,
        )
        policy_ctx = await self._pred_repo.get_complaint_policy_context(cid)
        sensitive = bool(policy_ctx and policy_ctx.sensitive)
        requires_hr = bool(policy_ctx and policy_ctx.requires_human_review)
        dept = (
            policy_ctx.department_code
            if policy_ctx and policy_ctx.department_code
            else SYNTHETIC_CATEGORY_DEPARTMENT.get(complaint.category_code.lower())
        )

        # Rule C: Sensitive or mandatory human-review complaints always preserve human oversight.
        if sensitive or requires_hr:
            rec = ProactiveRecommendationRecord(
                recommendation_id=uuid4(),
                recommendation_type=RecommendationType.HUMAN_FOLLOW_UP,
                target_type=RecommendationTargetType.COMPLAINT,
                target_id=cid,
                complaint_id=cid,
                department_code=dept,
                risk_level=pred.risk_level,
                title=f"Mandatory human review safeguarded for complaint {cid}",
                reason=(
                    "Sensitive or policy-gated complaint remains under mandatory human review "
                    "and identity protection regardless of SLA forecast."
                ),
                supporting_evidence={
                    "rule_id": "RULE_POLICY_SENSITIVE_HUMAN_REVIEW",
                    "sensitive": sensitive,
                    "requires_human_review": True,
                    "predicted_resolution_days": pred.predicted_resolution_days,
                    "sla_breach_probability": pred.sla_breach_probability,
                    "auto_close_blocked": True,
                },
                requires_human_authorization=True,
                status=RecommendationStatus.PENDING_REVIEW,
                source_component=PRIORITIZATION_COMPONENT_ID,
                model_version=pred.model_version,
                created_at=now,
                updated_at=now,
            )
            saved, _ = await self._emit_if_new(rec, request_id=request_id)
            created_or_existing.append(saved)

        if pred.prediction_status == PredictionStatus.COMPLETED:
            if pred.risk_level in {RiskLevel.HIGH, RiskLevel.CRITICAL}:
                rec_prio = ProactiveRecommendationRecord(
                    recommendation_id=uuid4(),
                    recommendation_type=RecommendationType.PRIORITY_REVIEW,
                    target_type=RecommendationTargetType.COMPLAINT,
                    target_id=cid,
                    complaint_id=cid,
                    department_code=dept,
                    risk_level=pred.risk_level,
                    title=f"Priority officer review recommended for {cid}",
                    reason=(
                        f"High SLA breach likelihood ({(pred.sla_breach_probability or 0.0):.0%}; "
                        f"already_overdue={pred.is_already_overdue}) needs priority review."
                    ),
                    supporting_evidence={
                        "rule_id": "RULE_SLA_HIGH_CRITICAL_PRIORITY",
                        "sla_breach_probability": pred.sla_breach_probability,
                        "predicted_resolution_days": pred.predicted_resolution_days,
                        "sla_target_days": pred.sla_target_days,
                        "is_already_overdue": pred.is_already_overdue,
                        "contributing_factors": list(pred.contributing_factors),
                    },
                    requires_human_authorization=True,
                    status=RecommendationStatus.PENDING_REVIEW,
                    source_component=PRIORITIZATION_COMPONENT_ID,
                    model_version=pred.model_version,
                    created_at=now,
                    updated_at=now,
                )
                saved, _ = await self._emit_if_new(rec_prio, request_id=request_id)
                created_or_existing.append(saved)

            if pred.risk_level == RiskLevel.CRITICAL or pred.is_already_overdue:
                rec_sup = ProactiveRecommendationRecord(
                    recommendation_id=uuid4(),
                    recommendation_type=RecommendationType.SUPERVISOR_NOTIFICATION,
                    target_type=RecommendationTargetType.COMPLAINT,
                    target_id=cid,
                    complaint_id=cid,
                    department_code=dept,
                    risk_level=pred.risk_level,
                    title=f"Supervisor escalation notice candidate for {cid}",
                    reason=(
                        "Critical SLA risk or active SLA breach detected; supervisor review "
                        "required before dispatching escalation."
                    ),
                    supporting_evidence={
                        "rule_id": "RULE_CRITICAL_OR_OVERDUE_SUPERVISOR",
                        "is_already_overdue": pred.is_already_overdue,
                        "sla_breach_probability": pred.sla_breach_probability,
                        "requires_supervisor_approval": True,
                    },
                    requires_human_authorization=True,
                    status=RecommendationStatus.PENDING_REVIEW,
                    source_component=PRIORITIZATION_COMPONENT_ID,
                    model_version=pred.model_version,
                    created_at=now,
                    updated_at=now,
                )
                saved, _ = await self._emit_if_new(rec_sup, request_id=request_id)
                created_or_existing.append(saved)
            elif pred.risk_level == RiskLevel.MODERATE:
                rec_mon = ProactiveRecommendationRecord(
                    recommendation_id=uuid4(),
                    recommendation_type=RecommendationType.SLA_RISK_MONITORING,
                    target_type=RecommendationTargetType.COMPLAINT,
                    target_id=cid,
                    complaint_id=cid,
                    department_code=dept,
                    risk_level=pred.risk_level,
                    title=f"SLA watchlist monitoring suggested for {cid}",
                    reason=(
                        f"Moderate SLA breach risk ({(pred.sla_breach_probability or 0.0):.0%}) "
                        "warrants periodic queue monitoring."
                    ),
                    supporting_evidence={
                        "rule_id": "RULE_SLA_MODERATE_MONITORING",
                        "sla_breach_probability": pred.sla_breach_probability,
                        "sla_target_days": pred.sla_target_days,
                    },
                    requires_human_authorization=True,
                    status=RecommendationStatus.PENDING_REVIEW,
                    source_component=PRIORITIZATION_COMPONENT_ID,
                    model_version=pred.model_version,
                    created_at=now,
                    updated_at=now,
                )
                saved, _ = await self._emit_if_new(rec_mon, request_id=request_id)
                created_or_existing.append(saved)

        return created_or_existing

    async def refresh_recommendations(
        self,
        *,
        actor_id: str,
        department_code: str | None = None,
        request_id: str | None = None,
    ) -> tuple[ProactiveRecommendationRecord, ...]:
        """Evaluate proactive escalation rules across active complaints, incidents, and depts."""
        now = self._clock.now_utc()
        emitted: list[ProactiveRecommendationRecord] = []
        dept_norm = department_code.strip().lower() if department_code else None

        async with self._tx.transaction():
            complaints = await self._pred_repo.list_all_complaints(limit=500)
            for comp in complaints:
                if comp.status not in {
                    ComplaintStatus.AWAITING_REVIEW,
                    ComplaintStatus.UNDER_REVIEW,
                }:
                    continue
                if dept_norm is not None:
                    comp_dept = (
                        comp.assigned_department_code.strip().lower()
                        if comp.assigned_department_code
                        else None
                    )
                    if comp_dept is None:
                        p_ctx = await self._pred_repo.get_complaint_policy_context(
                            comp.complaint_id
                        )
                        comp_dept = (
                            p_ctx.department_code.strip().lower()
                            if p_ctx and p_ctx.department_code
                            else SYNTHETIC_CATEGORY_DEPARTMENT.get(comp.category_code.lower())
                        )
                    if comp_dept != dept_norm:
                        continue
                emitted.extend(
                    await self._evaluate_complaint_rules(
                        comp,
                        actor_id=actor_id,
                        now=now,
                        request_id=request_id,
                    )
                )

            dept_report = await self._recurrence_service.analyze_departments(
                department_code=dept_norm
            )
            for dept in dept_report.departments:
                if not dept.ranking_eligible:
                    continue
                if (
                    dept.open_complaints >= self._settings.prediction_department_backlog_alert_count
                    or dept.overdue_complaints >= 2
                    or dept.predicted_workload_risk in {RiskLevel.HIGH, RiskLevel.CRITICAL}
                ):
                    rec_dept = ProactiveRecommendationRecord(
                        recommendation_id=uuid4(),
                        recommendation_type=RecommendationType.DEPARTMENT_WORKLOAD_REVIEW,
                        target_type=RecommendationTargetType.DEPARTMENT,
                        target_id=dept.department_code,
                        department_code=dept.department_code,
                        risk_level=dept.predicted_workload_risk,
                        title=f"Department workload review for {dept.department_code}",
                        reason=(
                            f"Department {dept.department_code} has {dept.open_complaints} open "
                            f"complaints ({dept.overdue_complaints} overdue; breach rate "
                            f"{(dept.sla_breach_rate or 0.0):.0%}) across "
                            f"{dept.historical_resolved_sample_size} historical samples."
                        ),
                        supporting_evidence={
                            "rule_id": "RULE_DEPARTMENT_WORKLOAD_THRESHOLD",
                            "open_complaints": dept.open_complaints,
                            "overdue_complaints": dept.overdue_complaints,
                            "sla_breach_rate": dept.sla_breach_rate,
                            "sample_size": dept.historical_resolved_sample_size,
                        },
                        requires_human_authorization=True,
                        status=RecommendationStatus.PENDING_REVIEW,
                        source_component=PRIORITIZATION_COMPONENT_ID,
                        model_version=None,
                        created_at=now,
                        updated_at=now,
                    )
                    saved, _ = await self._emit_if_new(rec_dept, request_id=request_id)
                    emitted.append(saved)

            incidents = await self._pred_repo.list_all_incidents(limit=200)
            for inc in incidents:
                if inc.status.value not in {"open", "monitoring"}:
                    continue
                member_pairs = await self._hist_repo.list_incident_complaints(inc.incident_id)
                inc_depts: set[str] = set()
                for _, member_comp in member_pairs:
                    m_dept = (
                        member_comp.assigned_department_code.strip().lower()
                        if member_comp.assigned_department_code
                        else None
                    )
                    if m_dept is None:
                        m_ctx = await self._pred_repo.get_complaint_policy_context(
                            member_comp.complaint_id
                        )
                        m_dept = (
                            m_ctx.department_code.strip().lower()
                            if m_ctx and m_ctx.department_code
                            else SYNTHETIC_CATEGORY_DEPARTMENT.get(
                                member_comp.category_code.lower()
                            )
                        )
                    if m_dept:
                        inc_depts.add(m_dept)
                inc_dept = (
                    next(iter(inc_depts))
                    if len(inc_depts) == 1
                    else (
                        dept_norm
                        if dept_norm and dept_norm in inc_depts
                        else SYNTHETIC_CATEGORY_DEPARTMENT.get(inc.category_code.lower())
                    )
                )
                if dept_norm is not None and dept_norm not in inc_depts:
                    continue
                risk_eval = await self._recurrence_service.evaluate_incident_risk(inc.incident_id)
                if risk_eval.spike_detected or risk_eval.recurrence_risk in {
                    RiskLevel.HIGH,
                    RiskLevel.CRITICAL,
                }:
                    rec_inc = ProactiveRecommendationRecord(
                        recommendation_id=uuid4(),
                        recommendation_type=RecommendationType.INCIDENT_INVESTIGATION,
                        target_type=RecommendationTargetType.INCIDENT,
                        target_id=str(inc.incident_id),
                        incident_id=inc.incident_id,
                        department_code=inc_dept,
                        risk_level=risk_eval.recurrence_risk,
                        title=f"Incident investigation recommended: {inc.incident_reference}",
                        reason=risk_eval.summary,
                        supporting_evidence={
                            "rule_id": "RULE_INCIDENT_SPIKE_INVESTIGATION",
                            **risk_eval.supporting_evidence,
                        },
                        requires_human_authorization=True,
                        status=RecommendationStatus.PENDING_REVIEW,
                        source_component=PRIORITIZATION_COMPONENT_ID,
                        model_version=None,
                        created_at=now,
                        updated_at=now,
                    )
                    saved, _ = await self._emit_if_new(rec_inc, request_id=request_id)
                    emitted.append(saved)

        return tuple(emitted)

    async def list_recommendations(
        self,
        *,
        status: RecommendationStatus | None = None,
        risk_level: RiskLevel | None = None,
        target_type: RecommendationTargetType | None = None,
        department_code: str | None = None,
        limit: int = 50,
        offset: int = 0,
    ) -> tuple[ProactiveRecommendationRecord, ...]:
        """List stored proactive recommendations filtered cleanly."""
        rows = await self._pred_repo.list_recommendations(
            status=status,
            risk_level=risk_level,
            target_type=target_type,
            department_code=department_code,
            limit=limit,
            offset=offset,
        )
        return tuple(rows)

    async def review_recommendation(
        self,
        recommendation_id: UUID,
        *,
        decision: Literal["approved", "rejected", "dismissed"],
        actor_id: str,
        actor_role: Role,
        caller_department_code: str | None = None,
        review_notes: str | None = None,
        request_id: str | None = None,
    ) -> ProactiveRecommendationRecord:
        """Authorize or reject a proactive recommendation with strict RBAC and auditing."""
        if actor_role not in {Role.OFFICER, Role.SUPERVISOR, Role.ADMIN}:
            raise AuthorizationError("Only authorized staff roles may review recommendations.")

        existing = await self._pred_repo.get_recommendation(recommendation_id)
        if existing is None:
            raise NotFoundError(f"Recommendation '{recommendation_id}' was not found.")

        if (
            actor_role in {Role.OFFICER, Role.SUPERVISOR}
            and caller_department_code
            and (
                not existing.department_code
                or existing.department_code.lower() != caller_department_code.strip().lower()
            )
        ):
            raise AuthorizationError(
                "Recommendation belongs to a different department outside your assigned scope."
            )

        if (
            decision == "approved"
            and existing.recommendation_type
            in {
                RecommendationType.SUPERVISOR_NOTIFICATION,
                RecommendationType.DEPARTMENT_WORKLOAD_REVIEW,
            }
            and actor_role not in {Role.SUPERVISOR, Role.ADMIN}
        ):
            raise AuthorizationError(
                "Supervisor or Admin privileges are required to approve escalation or "
                "department workload recommendations."
            )

        target_status = RecommendationStatus(decision)
        now = self._clock.now_utc()
        async with self._tx.transaction():
            updated = await self._pred_repo.review_recommendation(
                recommendation_id,
                new_status=target_status,
                reviewed_by_actor_id=mask_identifier(actor_id),
                review_notes=review_notes.strip() if review_notes else None,
                reviewed_at=now,
            )
            await self._audit_sink.record(
                AuditEntry(
                    complaint_id=updated.complaint_id,
                    actor_type=ActorType.USER,
                    actor_id=actor_id,
                    action="proactive_recommendation_reviewed",
                    timestamp=now,
                    reason=(
                        f"Authorized {actor_role.value} review decision '{target_status.value}' "
                        f"for recommendation {updated.recommendation_type.value}."
                    ),
                    request_id=request_id,
                    metadata={
                        "recommendation_id": str(updated.recommendation_id),
                        "recommendation_type": updated.recommendation_type.value,
                        "decision": target_status.value,
                        "reviewer_role": actor_role.value,
                        "target_type": updated.target_type.value,
                        "target_id": updated.target_id,
                    },
                )
            )
            return updated
