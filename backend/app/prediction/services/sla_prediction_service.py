"""SLA resolution duration and breach-risk prediction service."""

from __future__ import annotations

import logging
from collections.abc import Mapping, Sequence
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from uuid import uuid4

from pydantic import BaseModel, ConfigDict, Field

from app.core.config import Settings
from app.core.errors import NotFoundError, ServiceUnavailableError
from app.core.logging import APP_LOGGER_NAME
from app.core.security import mask_identifier
from app.database.engine import NoOpTransactionManager, TransactionManager
from app.interfaces.audit import AuditSink
from app.interfaces.clock import Clock
from app.interfaces.complaint import ComplaintRepository
from app.interfaces.master_data import MasterDataRepository
from app.interfaces.observability import ObservabilityTracer
from app.interfaces.prediction import ComplaintPolicyContext, PredictionRepository
from app.models.audit import AuditEntry
from app.models.complaint import ComplaintRecord
from app.models.enums import ActorType, ComplaintStatus, UrgencyLevel
from app.models.historical import HistoricalCaseRecord
from app.models.ids import parse_complaint_id
from app.models.prediction import (
    FEATURE_SCHEMA_VERSION,
    PredictionStatus,
    PredictiveModelRunRecord,
    RiskLevel,
    SLAPredictionRecord,
)
from app.prediction.evaluation.metrics import ModelDriftReport, compute_feature_drift_psi
from app.prediction.features.extractor import (
    SYNTHETIC_CATEGORY_DEPARTMENT,
    ObservationInput,
    extract_point_in_time_features,
    resolve_sla_target_days,
)
from app.prediction.training.pipeline import train_and_evaluate_sla_models
from app.prediction.training.registry import ModelArtifactRegistry

_sla_logger = logging.getLogger(f"{APP_LOGGER_NAME}.prediction.sla")

SLA_PREDICTION_COMPONENT_ID = "sla_prediction_service"


def _ensure_utc(dt: datetime) -> datetime:
    if dt.tzinfo is None or dt.utcoffset() is None:
        return dt.replace(tzinfo=UTC)
    return dt.astimezone(UTC)


class SLAAnalyticsItem(BaseModel):
    """Per-complaint SLA operational vs predictive posture summary."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    complaint_id: str
    category_code: str
    status: ComplaintStatus
    urgency: UrgencyLevel
    sla_target_days: float
    elapsed_days: float
    hours_remaining: float
    is_already_overdue: bool
    is_approaching_deadline: bool
    prediction: SLAPredictionRecord


class SLAAnalyticsOverview(BaseModel):
    """System-wide predictive + operational SLA overview for staff dashboards."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    generated_at: datetime
    active_model_version: str
    is_experimental: bool
    total_active_complaints: int = Field(ge=0)
    already_overdue_count: int = Field(ge=0)
    approaching_sla_deadline_count: int = Field(ge=0)
    likely_to_breach_count: int = Field(ge=0)
    insufficient_data_count: int = Field(ge=0)
    risk_distribution: dict[str, int]
    items: tuple[SLAAnalyticsItem, ...] = ()
    note: str


class SLAPredictionService:
    """Predicts expected resolution duration and SLA breach risk safely and transparently."""

    def __init__(
        self,
        *,
        prediction_repo: PredictionRepository,
        complaint_repo: ComplaintRepository,
        audit_sink: AuditSink,
        clock: Clock,
        settings: Settings,
        master_repo: MasterDataRepository | None = None,
        registry: ModelArtifactRegistry | None = None,
        transaction_manager: TransactionManager | None = None,
        tracer: ObservabilityTracer | None = None,
    ) -> None:
        self._pred_repo = prediction_repo
        self._complaint_repo = complaint_repo
        self._master_repo = master_repo
        self._audit_sink = audit_sink
        self._clock = clock
        self._settings = settings
        self._tx = (
            transaction_manager if transaction_manager is not None else NoOpTransactionManager()
        )
        self._tracer = tracer
        artifacts_path = Path(settings.prediction_model_artifacts_dir)
        if not artifacts_path.is_absolute():
            # Resolve relative to backend root (app/prediction/services -> backend).
            backend_root = Path(__file__).resolve().parents[3]
            artifacts_path = backend_root / artifacts_path
        self._registry = (
            registry
            if registry is not None
            else ModelArtifactRegistry(
                artifacts_dir=artifacts_path,
                active_version=settings.prediction_active_model_version,
                pinned_checksum_sha256=settings.prediction_pinned_model_checksum,
            )
        )

    @property
    def registry(self) -> ModelArtifactRegistry:
        """Expose artifact registry for controlled tests and runtime management."""
        return self._registry

    async def _resolve_department_and_sla(
        self,
        complaint: ComplaintRecord,
        *,
        explicit_department: str | None,
        policy_ctx_override: ComplaintPolicyContext | None = None,
        has_policy_override: bool = False,
        category_cache: dict[str, tuple[Any, Sequence[Any]]] | None = None,
    ) -> tuple[str | None, float, str | None, str | None, bool, bool]:
        policy_ctx = (
            policy_ctx_override
            if has_policy_override
            else await self._pred_repo.get_complaint_policy_context(complaint.complaint_id)
        )
        dept_code = (
            explicit_department.strip().lower()
            if explicit_department and explicit_department.strip()
            else None
        )
        configured_sla: int | None = None
        jurisdiction: str | None = None
        taluka: str | None = None
        sensitive = False
        requires_hr = False

        if policy_ctx is not None:
            configured_sla = policy_ctx.sla_days
            jurisdiction = policy_ctx.jurisdiction
            taluka = policy_ctx.taluka
            sensitive = policy_ctx.sensitive
            requires_hr = policy_ctx.requires_human_review
            if dept_code is None:
                dept_code = policy_ctx.department_code

        cat_norm = complaint.category_code.strip().lower()
        if configured_sla is None and self._master_repo is not None:
            if category_cache is not None and cat_norm in category_cache:
                cat_rec, cached_pairs = category_cache[cat_norm]
            else:
                try:
                    cat_rec = await self._master_repo.get_grievance_category(
                        cat_norm, active_only=True
                    )
                except ValueError:
                    cat_rec = None
                cached_pairs = (
                    await self._master_repo.list_mappings_for_category(cat_rec.id, active_only=True)
                    if cat_rec is not None
                    else ()
                )
                if category_cache is not None:
                    category_cache[cat_norm] = (cat_rec, cached_pairs)
            if cat_rec is not None:
                configured_sla = cat_rec.default_sla_days
                sensitive = sensitive or cat_rec.is_sensitive
                requires_hr = requires_hr or cat_rec.requires_human_review
                if dept_code is None and cached_pairs:
                    dept_code = cached_pairs[0][1].department_code

        if dept_code is None:
            dept_code = SYNTHETIC_CATEGORY_DEPARTMENT.get(cat_norm)

        sla_days = resolve_sla_target_days(
            cat_norm,
            configured_sla_days=configured_sla,
            fallback_sla_days=self._settings.prediction_default_sla_days,
        )
        return dept_code, sla_days, jurisdiction, taluka, sensitive, requires_hr

    def _classify_risk_level(
        self,
        *,
        breach_prob: float,
        is_already_overdue: bool,
    ) -> RiskLevel:
        if breach_prob >= self._settings.sla_risk_critical_threshold or (
            is_already_overdue and breach_prob >= self._settings.sla_risk_high_threshold
        ):
            return RiskLevel.CRITICAL
        if is_already_overdue or breach_prob >= self._settings.sla_risk_high_threshold:
            return RiskLevel.HIGH
        if breach_prob >= self._settings.sla_risk_moderate_threshold:
            return RiskLevel.MODERATE
        return RiskLevel.LOW

    @staticmethod
    def _extract_contributing_factors(
        *,
        snapshot_backlog: int,
        cat_sample_count: int,
        hist_median: float | None,
        hist_breach_rate: float | None,
        sla_days: float,
        incident_count: int,
        urgency: str,
        is_already_overdue: bool,
        elapsed_days: float,
        sensitive_policy: bool,
    ) -> tuple[str, ...]:
        factors: list[str] = []
        if is_already_overdue:
            factors.append(
                f"Complaint already overdue (elapsed {elapsed_days:.1f}d vs {sla_days:.1f}d SLA)"
            )
        elif elapsed_days >= sla_days * 0.75:
            factors.append(
                f"Approaching SLA deadline (elapsed {elapsed_days:.1f}d of {sla_days:.1f}d target)"
            )
        if snapshot_backlog >= 8:
            factors.append(
                f"Elevated unresolved department backlog ({snapshot_backlog} open/pending)"
            )
        if hist_median is not None and hist_median > sla_days:
            factors.append(
                f"Historical resolution latency ({hist_median:.1f}d median across "
                f"{cat_sample_count} prior cases) exceeds SLA"
            )
        if hist_breach_rate is not None and hist_breach_rate >= 0.45:
            factors.append(f"Elevated historical category SLA breach rate ({hist_breach_rate:.0%})")
        if incident_count >= 2:
            factors.append(f"Linked to active multi-complaint incident ({incident_count} reports)")
        if urgency in {"high", "urgent"}:
            factors.append(f"Elevated citizen urgency indicator ('{urgency}')")
        if sensitive_policy:
            factors.append("Sensitive/human-review policy safeguard active")
        if not factors:
            factors.append("Within normal category workload and historical resolution parameters")
        return tuple(factors)

    async def predict_for_complaint(
        self,
        complaint_id: str,
        *,
        actor_id: str,
        department_code: str | None = None,
        jurisdiction: str | None = None,
        taluka: str | None = None,
        persist: bool = True,
        request_id: str | None = None,
    ) -> SLAPredictionRecord:
        """Produce versioned SLA prediction distinguishing factual breach vs probability."""
        cleaned_id = complaint_id.strip().upper()
        parse_complaint_id(cleaned_id)
        complaint = await self._complaint_repo.get_by_id(cleaned_id)
        if complaint is None:
            raise NotFoundError(f"Complaint '{cleaned_id}' was not found.")

        now = self._clock.now_utc()
        (
            resolved_dept,
            sla_days,
            policy_juris,
            policy_taluka,
            is_sensitive_policy,
            _,
        ) = await self._resolve_department_and_sla(
            complaint,
            explicit_department=department_code,
        )
        eff_juris = jurisdiction or policy_juris
        eff_taluka = taluka or policy_taluka

        elapsed_days = max(
            0.0,
            (_ensure_utc(now) - _ensure_utc(complaint.created_at)).total_seconds() / 86400.0,
        )
        is_unresolved = complaint.status in {
            ComplaintStatus.AWAITING_REVIEW,
            ComplaintStatus.UNDER_REVIEW,
            ComplaintStatus.CLARIFICATION_REQUESTED,
            ComplaintStatus.RESOLUTION_PROPOSED,
            ComplaintStatus.REOPENED,
        }
        is_already_overdue = is_unresolved and elapsed_days > sla_days

        if not self._settings.prediction_enabled:
            record = SLAPredictionRecord(
                id=uuid4(),
                complaint_id=cleaned_id,
                model_version=self._registry.active_version,
                feature_schema_version=FEATURE_SCHEMA_VERSION,
                prediction_status=PredictionStatus.UNAVAILABLE,
                is_experimental=True,
                is_already_overdue=is_already_overdue,
                sla_target_days=sla_days,
                risk_level=RiskLevel.INSUFFICIENT_EVIDENCE,
                contributing_factors=("Predictive SLA service disabled by configuration.",),
                insufficient_data_reason="Predictive intelligence is disabled via configuration.",
                requested_by_actor_id=mask_identifier(actor_id),
                prediction_timestamp=now,
            )
            await self._record_prediction_audit_and_trace(record, actor_id, persist, request_id)
            return record

        try:
            bundle = self._registry.load_active_bundle()
        except ServiceUnavailableError as exc:
            record = SLAPredictionRecord(
                id=uuid4(),
                complaint_id=cleaned_id,
                model_version=self._registry.active_version,
                feature_schema_version=FEATURE_SCHEMA_VERSION,
                prediction_status=PredictionStatus.UNAVAILABLE,
                is_experimental=True,
                is_already_overdue=is_already_overdue,
                sla_target_days=sla_days,
                risk_level=RiskLevel.INSUFFICIENT_EVIDENCE,
                contributing_factors=("Trained SLA model artifact is currently unavailable.",),
                insufficient_data_reason=exc.message,
                requested_by_actor_id=mask_identifier(actor_id),
                prediction_timestamp=now,
            )
            await self._record_prediction_audit_and_trace(record, actor_id, persist, request_id)
            return record

        hist_cases = await self._pred_repo.list_all_historical_cases(limit=5000)
        all_complaints = await self._pred_repo.list_all_complaints(limit=2000)
        inc_counts = await self._pred_repo.get_complaint_incident_counts()

        record = self._score_complaint_from_prefetched(
            complaint=complaint,
            cleaned_id=cleaned_id,
            actor_id=actor_id,
            now=now,
            bundle=bundle,
            hist_cases=hist_cases,
            all_complaints=all_complaints,
            inc_counts=inc_counts,
            resolved_dept=resolved_dept,
            sla_days=sla_days,
            eff_juris=eff_juris,
            eff_taluka=eff_taluka,
            is_sensitive_policy=is_sensitive_policy,
            elapsed_days=elapsed_days,
            is_already_overdue=is_already_overdue,
        )
        await self._record_prediction_audit_and_trace(record, actor_id, persist, request_id)
        return record

    def _score_complaint_from_prefetched(
        self,
        *,
        complaint: ComplaintRecord,
        cleaned_id: str,
        actor_id: str,
        now: datetime,
        bundle: Any,
        hist_cases: Sequence[HistoricalCaseRecord],
        all_complaints: Sequence[ComplaintRecord],
        inc_counts: Mapping[str, int],
        resolved_dept: str | None,
        sla_days: float,
        eff_juris: str | None,
        eff_taluka: str | None,
        is_sensitive_policy: bool,
        elapsed_days: float,
        is_already_overdue: bool,
    ) -> SLAPredictionRecord:
        open_statuses = {ComplaintStatus.AWAITING_REVIEW, ComplaintStatus.UNDER_REVIEW}
        active_backlog = 0
        for comp_item in all_complaints:
            if comp_item.complaint_id == cleaned_id or comp_item.status not in open_statuses:
                continue
            item_cat = comp_item.category_code.strip().lower()
            item_dept = SYNTHETIC_CATEGORY_DEPARTMENT.get(item_cat)
            if (resolved_dept and item_dept == resolved_dept) or (
                not resolved_dept and item_cat == complaint.category_code.strip().lower()
            ):
                active_backlog += 1

        obs = ObservationInput(
            category_code=complaint.category_code.strip().lower(),
            subcategory_code=None,
            department_code=resolved_dept,
            jurisdiction=eff_juris,
            taluka=eff_taluka,
            locality=complaint.location,
            urgency=complaint.urgency.value,
            reported_at=complaint.created_at,
            sla_target_days=sla_days,
            incident_complaint_count=inc_counts.get(cleaned_id, 0),
        )
        snapshot = extract_point_in_time_features(
            obs,
            historical_cases=hist_cases,
            active_department_backlog=active_backlog,
            reference_time=now,
            fallback_sla_days=self._settings.prediction_default_sla_days,
        )

        min_req = self._settings.prediction_min_historical_samples
        cat_n = max(
            snapshot.historical_category_sample_count,
            bundle.category_sample_counts.get(obs.category_code, 0),
        )
        dept_n = (
            max(
                snapshot.historical_department_sample_count,
                bundle.department_sample_counts.get(resolved_dept, 0),
            )
            if resolved_dept is not None
            else cat_n
        )
        if resolved_dept is not None and dept_n < min_req:
            insufficient_reason = (
                f"Insufficient historical data for department '{resolved_dept}' "
                f"(observed {dept_n} resolved cases; minimum {min_req} required)."
            )
            return SLAPredictionRecord(
                id=uuid4(),
                complaint_id=cleaned_id,
                model_version=bundle.model_version,
                feature_schema_version=FEATURE_SCHEMA_VERSION,
                prediction_status=PredictionStatus.INSUFFICIENT_DATA,
                is_experimental=bundle.is_experimental,
                is_already_overdue=is_already_overdue,
                sla_target_days=sla_days,
                risk_level=RiskLevel.INSUFFICIENT_EVIDENCE,
                contributing_factors=(insufficient_reason,),
                feature_snapshot=snapshot.to_safe_snapshot(),
                insufficient_data_reason=insufficient_reason,
                requested_by_actor_id=mask_identifier(actor_id),
                prediction_timestamp=now,
            )

        if cat_n < min_req:
            insufficient_reason = (
                f"Insufficient historical data for category '{obs.category_code}' "
                f"(observed {cat_n} resolved cases; minimum {min_req} required)."
            )
            return SLAPredictionRecord(
                id=uuid4(),
                complaint_id=cleaned_id,
                model_version=bundle.model_version,
                feature_schema_version=FEATURE_SCHEMA_VERSION,
                prediction_status=PredictionStatus.INSUFFICIENT_DATA,
                is_experimental=bundle.is_experimental,
                is_already_overdue=is_already_overdue,
                sla_target_days=sla_days,
                risk_level=RiskLevel.INSUFFICIENT_EVIDENCE,
                contributing_factors=(insufficient_reason,),
                feature_snapshot=snapshot.to_safe_snapshot(),
                insufficient_data_reason=insufficient_reason,
                requested_by_actor_id=mask_identifier(actor_id),
                prediction_timestamp=now,
            )

        ml_days, ml_prob = bundle.predict_single(snapshot.to_model_features())
        backlog_excess = max(0, snapshot.department_open_backlog - 12)
        backlog_day_adj = min(3.0, backlog_excess * 0.14)
        pred_days = round(
            max(elapsed_days if is_already_overdue else 0.0, ml_days + backlog_day_adj), 2
        )

        age_ratio = elapsed_days / sla_days if sla_days > 0 else 0.0
        prob_adj = min(0.28, backlog_excess * 0.012) + (0.12 if age_ratio >= 0.85 else 0.0)
        breach_prob = round(min(0.99, max(0.01, ml_prob + prob_adj)), 4)
        within_sla_prob = round(1.0 - breach_prob, 4)
        delay_days = round(max(0.0, pred_days - sla_days), 2)
        delay_min = round(max(0.0, delay_days - bundle.residual_low_offset_days), 2)
        delay_max = round(delay_days + bundle.residual_high_offset_days, 2)

        risk_level = self._classify_risk_level(
            breach_prob=breach_prob,
            is_already_overdue=is_already_overdue,
        )
        factors = self._extract_contributing_factors(
            snapshot_backlog=snapshot.department_open_backlog,
            cat_sample_count=cat_n,
            hist_median=snapshot.historical_median_resolution_days,
            hist_breach_rate=snapshot.historical_breach_rate,
            sla_days=sla_days,
            incident_count=snapshot.incident_complaint_count,
            urgency=snapshot.urgency,
            is_already_overdue=is_already_overdue,
            elapsed_days=elapsed_days,
            sensitive_policy=is_sensitive_policy,
        )

        return SLAPredictionRecord(
            id=uuid4(),
            complaint_id=cleaned_id,
            model_version=bundle.model_version,
            feature_schema_version=FEATURE_SCHEMA_VERSION,
            prediction_status=PredictionStatus.COMPLETED,
            is_experimental=bundle.is_experimental,
            is_already_overdue=is_already_overdue,
            predicted_resolution_days=pred_days,
            sla_target_days=sla_days,
            sla_breach_probability=breach_prob,
            resolution_within_sla_probability=within_sla_prob,
            estimated_delay_days=delay_days,
            estimated_delay_range_min_days=delay_min,
            estimated_delay_range_max_days=delay_max,
            risk_level=risk_level,
            contributing_factors=factors,
            feature_snapshot=snapshot.to_safe_snapshot(),
            insufficient_data_reason=None,
            requested_by_actor_id=mask_identifier(actor_id),
            prediction_timestamp=now,
        )

    async def predict_for_complaints_batch(
        self,
        complaints: Sequence[ComplaintRecord],
        *,
        actor_id: str,
        policy_decisions_by_cid: Mapping[str, Sequence[Any]] | None = None,
        all_complaints_cache: Sequence[ComplaintRecord] | None = None,
    ) -> dict[str, SLAPredictionRecord]:
        """Compute non-persisted SLA predictions for many complaints with O(1) prefetch queries."""
        if not complaints:
            return {}
        now = self._clock.now_utc()
        bundle: Any = None
        unavailable_reason: str | None = None
        if not self._settings.prediction_enabled:
            unavailable_reason = "Predictive intelligence is disabled via configuration."
        else:
            try:
                bundle = self._registry.load_active_bundle()
            except ServiceUnavailableError as exc:
                unavailable_reason = exc.message

        hist_cases: Sequence[HistoricalCaseRecord] = ()
        all_complaints: Sequence[ComplaintRecord] = ()
        inc_counts: Mapping[str, int] = {}
        if unavailable_reason is None:
            hist_cases = await self._pred_repo.list_all_historical_cases(limit=5000)
            all_complaints = (
                tuple(all_complaints_cache)
                if all_complaints_cache is not None
                else await self._pred_repo.list_all_complaints(limit=2000)
            )
            inc_counts = await self._pred_repo.get_complaint_incident_counts()

        cat_cache: dict[str, tuple[Any, Sequence[Any]]] = {}
        unresolved_statuses = {
            ComplaintStatus.AWAITING_REVIEW,
            ComplaintStatus.UNDER_REVIEW,
            ComplaintStatus.CLARIFICATION_REQUESTED,
            ComplaintStatus.RESOLUTION_PROPOSED,
            ComplaintStatus.REOPENED,
        }
        results: dict[str, SLAPredictionRecord] = {}
        for comp in complaints:
            cid = comp.complaint_id
            policy_ctx_override: ComplaintPolicyContext | None = None
            has_policy_override = False
            if policy_decisions_by_cid is not None and cid in policy_decisions_by_cid:
                has_policy_override = True
                decs = policy_decisions_by_cid[cid]
                if decs:
                    latest = decs[-1]
                    policy_ctx_override = ComplaintPolicyContext(
                        sla_days=getattr(latest, "sla_days", None),
                        department_code=(
                            latest.selected_department.department_code
                            if getattr(latest, "selected_department", None) is not None
                            else None
                        ),
                        jurisdiction=None,
                        taluka=None,
                        sensitive=bool(getattr(latest, "sensitive", False)),
                        requires_human_review=bool(getattr(latest, "requires_human_review", False)),
                    )
            resolved_dept, sla_days, pol_j, pol_t, is_sens, _ = (
                await self._resolve_department_and_sla(
                    comp,
                    explicit_department=comp.assigned_department_code,
                    policy_ctx_override=policy_ctx_override,
                    has_policy_override=has_policy_override,
                    category_cache=cat_cache,
                )
            )
            elapsed_days = max(
                0.0,
                (_ensure_utc(now) - _ensure_utc(comp.created_at)).total_seconds() / 86400.0,
            )
            is_overdue = (comp.status in unresolved_statuses) and elapsed_days > sla_days
            if unavailable_reason is not None:
                results[cid] = SLAPredictionRecord(
                    id=uuid4(),
                    complaint_id=cid,
                    model_version=self._registry.active_version,
                    feature_schema_version=FEATURE_SCHEMA_VERSION,
                    prediction_status=PredictionStatus.UNAVAILABLE,
                    is_experimental=True,
                    is_already_overdue=is_overdue,
                    sla_target_days=sla_days,
                    risk_level=RiskLevel.INSUFFICIENT_EVIDENCE,
                    contributing_factors=(unavailable_reason,),
                    insufficient_data_reason=unavailable_reason,
                    requested_by_actor_id=mask_identifier(actor_id),
                    prediction_timestamp=now,
                )
            else:
                results[cid] = self._score_complaint_from_prefetched(
                    complaint=comp,
                    cleaned_id=cid,
                    actor_id=actor_id,
                    now=now,
                    bundle=bundle,
                    hist_cases=hist_cases,
                    all_complaints=all_complaints,
                    inc_counts=inc_counts,
                    resolved_dept=resolved_dept,
                    sla_days=sla_days,
                    eff_juris=pol_j,
                    eff_taluka=pol_t,
                    is_sensitive_policy=is_sens,
                    elapsed_days=elapsed_days,
                    is_already_overdue=is_overdue,
                )
        return results

    async def _record_prediction_audit_and_trace(
        self,
        record: SLAPredictionRecord,
        actor_id: str,
        persist: bool,
        request_id: str | None,
    ) -> None:
        if persist:
            async with self._tx.transaction():
                await self._pred_repo.save_sla_prediction(record)
                await self._audit_sink.record(
                    AuditEntry(
                        complaint_id=record.complaint_id,
                        actor_type=ActorType.AI_SYSTEM,
                        actor_id=f"ai_system:{SLA_PREDICTION_COMPONENT_ID}",
                        action="sla_prediction_generated",
                        timestamp=record.prediction_timestamp,
                        component_id=SLA_PREDICTION_COMPONENT_ID,
                        reason=(
                            f"Generated SLA prediction status='{record.prediction_status.value}' "
                            f"risk='{record.risk_level.value}' (advisory only)."
                        ),
                        confidence=record.sla_breach_probability,
                        request_id=request_id,
                        metadata={
                            "prediction_id": str(record.id),
                            "model_version": record.model_version,
                            "feature_schema_version": record.feature_schema_version,
                            "is_experimental": record.is_experimental,
                            "is_already_overdue": record.is_already_overdue,
                            "risk_level": record.risk_level.value,
                            "requested_by": mask_identifier(actor_id),
                        },
                    )
                )
        if self._tracer is not None:
            self._tracer.trace_event(
                "ai.prediction.sla",
                attributes={
                    "complaint_id": record.complaint_id,
                    "model_version": record.model_version,
                    "status": record.prediction_status.value,
                    "risk_level": record.risk_level.value,
                    "is_already_overdue": record.is_already_overdue,
                },
            )

    async def get_sla_analytics_overview(
        self,
        *,
        actor_id: str,
        department_code: str | None = None,
        limit: int = 100,
    ) -> SLAAnalyticsOverview:
        """Compute active unresolved SLA overview separating overdue vs predicted risk."""
        now = self._clock.now_utc()
        dept_norm = department_code.strip().lower() if department_code else None
        complaints = await self._pred_repo.list_all_complaints(
            limit=max(limit, 500) if dept_norm is not None else limit
        )
        active = []
        for comp in complaints:
            if comp.status not in {ComplaintStatus.AWAITING_REVIEW, ComplaintStatus.UNDER_REVIEW}:
                continue
            if dept_norm is not None:
                c_dept, _, _, _, _, _ = await self._resolve_department_and_sla(
                    comp, explicit_department=comp.assigned_department_code
                )
                if not c_dept or c_dept.lower() != dept_norm:
                    continue
            active.append(comp)
            if len(active) >= limit:
                break
        risk_dist: dict[str, int] = {r.value: 0 for r in RiskLevel}
        overdue_cnt = 0
        approaching_cnt = 0
        likely_breach_cnt = 0
        insufficient_cnt = 0
        items: list[SLAAnalyticsItem] = []

        batch_preds = await self.predict_for_complaints_batch(
            active,
            actor_id=actor_id,
            all_complaints_cache=complaints,
        )
        for comp in active:
            pred = batch_preds[comp.complaint_id]
            sla_days = pred.sla_target_days or float(self._settings.prediction_default_sla_days)
            elapsed = max(
                0.0, (_ensure_utc(now) - _ensure_utc(comp.created_at)).total_seconds() / 86400.0
            )
            hours_left = round((sla_days - elapsed) * 24.0, 2)
            approaching = (not pred.is_already_overdue) and (
                0.0 <= hours_left <= float(self._settings.prediction_approaching_sla_hours)
            )
            if pred.is_already_overdue:
                overdue_cnt += 1
            if approaching:
                approaching_cnt += 1
            if pred.risk_level in {RiskLevel.HIGH, RiskLevel.CRITICAL}:
                likely_breach_cnt += 1
            if pred.prediction_status == PredictionStatus.INSUFFICIENT_DATA:
                insufficient_cnt += 1
            risk_dist[pred.risk_level.value] = risk_dist.get(pred.risk_level.value, 0) + 1
            items.append(
                SLAAnalyticsItem(
                    complaint_id=comp.complaint_id,
                    category_code=comp.category_code,
                    status=comp.status,
                    urgency=comp.urgency,
                    sla_target_days=sla_days,
                    elapsed_days=round(elapsed, 2),
                    hours_remaining=hours_left,
                    is_already_overdue=pred.is_already_overdue,
                    is_approaching_deadline=approaching,
                    prediction=pred,
                )
            )

        items.sort(
            key=lambda x: (
                not x.is_already_overdue,
                -(x.prediction.sla_breach_probability or 0.0),
                x.complaint_id,
            )
        )
        active_version = self._registry.active_version
        is_exp = True
        try:
            bundle = self._registry.load_active_bundle()
            active_version = bundle.model_version
            is_exp = bundle.is_experimental
        except ServiceUnavailableError:
            pass

        return SLAAnalyticsOverview(
            generated_at=now,
            active_model_version=active_version,
            is_experimental=is_exp,
            total_active_complaints=len(items),
            already_overdue_count=overdue_cnt,
            approaching_sla_deadline_count=approaching_cnt,
            likely_to_breach_count=likely_breach_cnt,
            insufficient_data_count=insufficient_cnt,
            risk_distribution=risk_dist,
            items=tuple(items),
            note=(
                "Predicted SLA breach probabilities are experimental advisories and are "
                "explicitly separated from actual overdue status."
            ),
        )

    async def evaluate_drift_snapshot(
        self,
        *,
        minimum_samples: int = 20,
        department_code: str | None = None,
    ) -> ModelDriftReport:
        """Compare recent logged predictions' feature snapshots against training baseline."""
        bundle = self._registry.load_active_bundle()
        recent_preds = await self._pred_repo.list_recent_predictions(limit=250)
        dept_norm = department_code.strip().lower() if department_code else None
        if dept_norm is not None:
            comp_by_id = {
                c.complaint_id: c for c in await self._pred_repo.list_all_complaints(limit=500)
            }
            filtered_preds: list[SLAPredictionRecord] = []
            dept_cache: dict[str, str | None] = {}
            for pred in recent_preds:
                if pred.complaint_id not in dept_cache:
                    comp = comp_by_id.get(pred.complaint_id)
                    if comp is None:
                        comp = await self._complaint_repo.get_by_id(pred.complaint_id)
                    if comp is not None:
                        c_dept, _, _, _, _, _ = await self._resolve_department_and_sla(
                            comp, explicit_department=comp.assigned_department_code
                        )
                        dept_cache[pred.complaint_id] = c_dept.lower() if c_dept else None
                    else:
                        p_ctx = await self._pred_repo.get_complaint_policy_context(
                            pred.complaint_id
                        )
                        dept_cache[pred.complaint_id] = (
                            p_ctx.department_code.lower()
                            if p_ctx and p_ctx.department_code
                            else None
                        )
                if dept_cache.get(pred.complaint_id) == dept_norm:
                    filtered_preds.append(pred)
            recent_preds = tuple(filtered_preds)
        recent_obs: dict[str, list[float]] = {
            feat: [] for feat in bundle.baseline_numeric_distributions
        }
        for pred in recent_preds:
            if pred.prediction_status != PredictionStatus.COMPLETED:
                continue
            for feat in recent_obs:
                val: Any = pred.feature_snapshot.get(feat)
                if val is not None:
                    recent_obs[feat].append(float(val))
        return compute_feature_drift_psi(
            model_version=bundle.model_version,
            baseline_distributions=bundle.baseline_numeric_distributions,
            recent_observations=recent_obs,
            minimum_required_samples=minimum_samples,
        )

    async def train_and_register_from_cases(
        self,
        cases: list[HistoricalCaseRecord],
        *,
        model_version: str,
        training_dataset_version: str,
        trained_by: str,
        artifacts_dir: Path | None = None,
    ) -> PredictiveModelRunRecord:
        """Execute time-aware training pipeline and persist registered run in DB."""
        now = self._clock.now_utc()
        train_res = train_and_evaluate_sla_models(
            cases,
            model_version=model_version,
            training_dataset_version=training_dataset_version,
            trained_by=trained_by,
            artifacts_dir=artifacts_dir,
            fallback_sla_days=float(self._settings.prediction_default_sla_days),
            now=now,
        )
        self._registry.set_in_memory_bundle(train_res.bundle)
        async with self._tx.transaction():
            saved = await self._pred_repo.save_model_run(train_res.model_run, activate=True)
            await self._audit_sink.record(
                AuditEntry(
                    actor_type=ActorType.SYSTEM,
                    actor_id=trained_by,
                    action="sla_model_trained",
                    timestamp=now,
                    component_id=SLA_PREDICTION_COMPONENT_ID,
                    reason=train_res.selected_rationale,
                    request_id=None,
                    metadata={
                        "model_version": saved.model_version,
                        "model_family": saved.model_family,
                        "is_experimental": saved.is_experimental,
                        "train_samples": saved.train_sample_count,
                        "val_samples": saved.validation_sample_count,
                        "test_samples": saved.test_sample_count,
                    },
                )
            )
            return saved
