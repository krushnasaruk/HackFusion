"""Recurrence detection, trend intelligence, incident risk, and workload analytics service."""

from __future__ import annotations

import statistics
from collections import Counter, defaultdict
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field

from app.core.config import Settings
from app.core.errors import NotFoundError
from app.interfaces.clock import Clock
from app.interfaces.historical import HistoricalRepository
from app.interfaces.master_data import MasterDataRepository
from app.interfaces.prediction import PredictionRepository
from app.models.enums import ComplaintStatus
from app.models.historical import ResolutionStatus
from app.models.prediction import DepartmentWorkloadMetrics, RecurrenceTrendItem, RiskLevel
from app.prediction.features.extractor import SYNTHETIC_CATEGORY_DEPARTMENT, resolve_sla_target_days


def _ensure_utc(dt: datetime) -> datetime:
    if dt.tzinfo is None or dt.utcoffset() is None:
        return dt.replace(tzinfo=UTC)
    return dt.astimezone(UTC)


class IncidentRiskAssessment(BaseModel):
    """Advisory incident risk summary combining complaint cluster volume and SLA state."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    incident_id: UUID
    incident_reference: str
    title: str
    category_code: str
    locality: str | None = None
    jurisdiction: str
    status: str
    linked_complaint_count: int = Field(ge=0)
    recent_24h_count: int = Field(ge=0)
    recent_7d_count: int = Field(ge=0)
    overdue_linked_complaints: int = Field(ge=0)
    sensitive_case_involved: bool = False
    spike_detected: bool
    recurrence_risk: RiskLevel
    supporting_evidence: dict[str, Any] = Field(default_factory=dict)
    summary: str
    evaluated_at: datetime


class TrendIntelligenceReport(BaseModel):
    """Explainable recurrence and trend intelligence briefing."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    generated_at: datetime
    window_days: int
    total_recent_observations: int = Field(ge=0)
    total_previous_observations: int = Field(ge=0)
    sufficient_data: bool
    trends: tuple[RecurrenceTrendItem, ...] = ()
    limitations: tuple[str, ...] = ()


class DepartmentAnalyticsReport(BaseModel):
    """Department workload report preserving explicit sample-size sufficiency rules."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    generated_at: datetime
    window_days: int
    minimum_ranking_sample_size: int
    departments: tuple[DepartmentWorkloadMetrics, ...] = ()
    note: str


class RecurrencePredictionService:
    """Identifies locality/category recurrence trends, incident risk, and department workload."""

    def __init__(
        self,
        *,
        prediction_repo: PredictionRepository,
        historical_repo: HistoricalRepository,
        clock: Clock,
        settings: Settings,
        master_repo: MasterDataRepository | None = None,
    ) -> None:
        self._pred_repo = prediction_repo
        self._hist_repo = historical_repo
        self._master_repo = master_repo
        self._clock = clock
        self._settings = settings

    @staticmethod
    def _normalize_locality(raw: str | None) -> str | None:
        if not raw:
            return None
        cleaned = " ".join(raw.strip().split())
        if not cleaned or cleaned.lower() in {"campus", "unknown", "unspecified", "na", "n/a"}:
            return None
        return cleaned

    async def analyze_trends(
        self,
        *,
        window_days: int | None = None,
        min_samples: int = 3,
        department_code: str | None = None,
    ) -> TrendIntelligenceReport:
        """Analyze recent vs prior windows across historical + active complaints conservatively."""
        now = self._clock.now_utc()
        win = window_days or self._settings.prediction_trend_window_days
        recent_start = now - timedelta(days=win)
        prev_start = now - timedelta(days=win * 2)

        complaints = await self._pred_repo.list_all_complaints(limit=2000)
        hist_cases = await self._pred_repo.list_all_historical_cases(limit=5000)
        if department_code is not None:
            dept_norm = department_code.strip().lower()
            hist_cases = tuple(
                h
                for h in hist_cases
                if (
                    h.department_code.strip().lower()
                    if h.department_code
                    else SYNTHETIC_CATEGORY_DEPARTMENT.get(h.category_code.lower(), "")
                )
                == dept_norm
            )
            scoped_complaints = []
            for c in complaints:
                c_dept = (
                    c.assigned_department_code.strip().lower()
                    if c.assigned_department_code
                    else None
                )
                if c_dept is None:
                    p_ctx = await self._pred_repo.get_complaint_policy_context(c.complaint_id)
                    c_dept = (
                        p_ctx.department_code.strip().lower()
                        if p_ctx and p_ctx.department_code
                        else SYNTHETIC_CATEGORY_DEPARTMENT.get(c.category_code.lower())
                    )
                if c_dept == dept_norm:
                    scoped_complaints.append(c)
            complaints = tuple(scoped_complaints)

        # Track (category_code, locality) and category aggregates cleanly.
        recent_loc: Counter[tuple[str, str]] = Counter()
        prev_loc: Counter[tuple[str, str]] = Counter()
        resolved_loc_dates: dict[tuple[str, str], datetime] = {}
        post_res_repeats: Counter[tuple[str, str]] = Counter()
        juris_by_loc: dict[tuple[str, str], str] = {}

        all_events: list[tuple[str, str | None, str | None, datetime, bool]] = []
        for h in hist_cases:
            rep = _ensure_utc(h.reported_at)
            loc = self._normalize_locality(h.locality)
            is_res = h.resolution_status in {ResolutionStatus.RESOLVED, ResolutionStatus.CLOSED}
            all_events.append((h.category_code.lower(), loc, h.jurisdiction, rep, is_res))
            if is_res and loc is not None and h.resolved_at is not None:
                res_dt = _ensure_utc(h.resolved_at)
                key = (h.category_code.lower(), loc.lower())
                if key not in resolved_loc_dates or res_dt < resolved_loc_dates[key]:
                    resolved_loc_dates[key] = res_dt

        for c in complaints:
            rep = _ensure_utc(c.created_at)
            loc = self._normalize_locality(c.location)
            is_res = c.status in {ComplaintStatus.RESOLVED, ComplaintStatus.CLOSED}
            all_events.append((c.category_code.lower(), loc, None, rep, is_res))

        total_recent = 0
        total_prev = 0
        for cat, loc, juris, rep_dt, _ in all_events:
            if rep_dt >= recent_start:
                total_recent += 1
                if loc is not None:
                    key = (cat, loc)
                    recent_loc[key] += 1
                    if juris:
                        juris_by_loc[key] = juris
                    earliest_res = resolved_loc_dates.get((cat, loc.lower()))
                    if earliest_res is not None and rep_dt > earliest_res:
                        post_res_repeats[key] += 1
            elif rep_dt >= prev_start:
                total_prev += 1
                if loc is not None:
                    prev_loc[(cat, loc)] += 1
                    if juris:
                        juris_by_loc[(cat, loc)] = juris

        limitations: list[str] = [
            "Statistical trend summaries describe observed volumes and never prove root cause."
        ]
        if any(h.is_synthetic for h in hist_cases):
            limitations.append(
                "Trend baseline includes synthetic Phase 6/7 benchmark records (is_synthetic=true)."
            )

        keys = set(recent_loc.keys()) | set(prev_loc.keys())
        trend_items: list[RecurrenceTrendItem] = []

        for key in sorted(keys, key=lambda k: (-(recent_loc[k] + post_res_repeats[k]), k)):
            cat, loc = key
            r_cnt = recent_loc[key]
            p_cnt = prev_loc[key]
            rep_cnt = post_res_repeats[key]
            if r_cnt + p_cnt == 0:
                continue

            sufficient = (r_cnt + p_cnt) >= min_samples
            growth: float | None = None
            if sufficient:
                growth = round(r_cnt / max(1, p_cnt), 2)

            item_lims: list[str] = []
            if not sufficient:
                item_lims.append(
                    f"Insufficient samples ({r_cnt + p_cnt} < {min_samples}); direction omitted."
                )
                summary = (
                    f"Insufficient evidence for trend assessment in '{loc}' ({cat}): "
                    f"only {r_cnt} recent and {p_cnt} prior observation(s)."
                )
            elif rep_cnt > 0:
                summary = (
                    f"Recurring post-resolution reports detected for '{cat}' in '{loc}': "
                    f"{r_cnt} recent case(s) vs {p_cnt} in prior {win}d window "
                    f"({rep_cnt} after earlier resolution)."
                )
            elif growth is not None and growth >= 1.5 and r_cnt >= min_samples:
                summary = (
                    f"Rising volume of '{cat}' grievances in '{loc}': "
                    f"{r_cnt} recent case(s) vs {p_cnt} in prior {win}d ({growth:.2f}x)."
                )
            else:
                summary = f"Observed {r_cnt} recent vs {p_cnt} prior '{cat}' report(s) in '{loc}'."

            trend_items.append(
                RecurrenceTrendItem(
                    trend_type=(
                        "post_resolution_recurrence"
                        if rep_cnt > 0
                        else ("rising_locality_cluster" if (growth or 0.0) >= 1.5 else "baseline")
                    ),
                    subject_key=f"{cat}::{loc}",
                    category_code=cat,
                    locality=loc,
                    jurisdiction=juris_by_loc.get(key),
                    window_days=win,
                    recent_count=r_cnt,
                    previous_count=p_cnt,
                    post_resolution_repeat_count=rep_cnt,
                    growth_ratio=growth,
                    sufficient_evidence=sufficient,
                    summary=summary,
                    limitations=tuple(item_lims),
                )
            )

        sufficient_overall = (total_recent + total_prev) >= min_samples
        if not sufficient_overall:
            limitations.append(
                f"Insufficient aggregate records in last {win * 2} days for reliable trend check."
            )

        return TrendIntelligenceReport(
            generated_at=now,
            window_days=win,
            total_recent_observations=total_recent,
            total_previous_observations=total_prev,
            sufficient_data=sufficient_overall,
            trends=tuple(trend_items[:40]),
            limitations=tuple(limitations),
        )

    async def analyze_departments(
        self,
        *,
        window_days: int | None = None,
        department_code: str | None = None,
    ) -> DepartmentAnalyticsReport:
        """Compute department open/pending/overdue load, SLA durations, and sample sufficiency."""
        now = self._clock.now_utc()
        win = window_days or self._settings.prediction_trend_window_days
        min_dept_samples = self._settings.prediction_min_department_samples

        complaints = await self._pred_repo.list_all_complaints(limit=2000)
        hist_cases = await self._pred_repo.list_all_historical_cases(limit=5000)
        incidents = await self._pred_repo.list_all_incidents(limit=1000)

        dept_names: dict[str, str] = {}
        if self._master_repo is not None:
            for d in await self._master_repo.list_departments(
                active_only=False, limit=500, offset=0
            ):
                dept_names[d.department_code] = d.department_name

        known_depts: set[str] = set(dept_names.keys())
        for h in hist_cases:
            if h.department_code:
                known_depts.add(h.department_code.strip().lower())

        open_by_dept: Counter[str] = Counter()
        pending_by_dept: Counter[str] = Counter()
        overdue_by_dept: Counter[str] = Counter()
        cat_dist_by_dept: dict[str, Counter[str]] = defaultdict(Counter)
        hist_total_by_dept: Counter[str] = Counter()
        hist_durations_by_dept: dict[str, list[float]] = defaultdict(list)
        hist_breaches_by_dept: Counter[str] = Counter()
        inc_count_by_dept: Counter[str] = Counter()

        # Attribute historical cases cleanly.
        for h in hist_cases:
            dcode = (
                h.department_code.strip().lower()
                if h.department_code
                else SYNTHETIC_CATEGORY_DEPARTMENT.get(h.category_code.lower(), "unassigned")
            )
            known_depts.add(dcode)
            hist_total_by_dept[dcode] += 1
            cat_dist_by_dept[dcode][h.category_code.lower()] += 1
            if h.resolution_status == ResolutionStatus.PENDING:
                pending_by_dept[dcode] += 1
            elif h.resolved_at is not None:
                dur = max(
                    0.0,
                    (_ensure_utc(h.resolved_at) - _ensure_utc(h.reported_at)).total_seconds()
                    / 86400.0,
                )
                hist_durations_by_dept[dcode].append(dur)
                sla_days = resolve_sla_target_days(
                    h.category_code,
                    fallback_sla_days=float(self._settings.prediction_default_sla_days),
                )
                if dur > sla_days:
                    hist_breaches_by_dept[dcode] += 1

        # Attribute active submitted complaints using policy selection or category fallback.
        for comp in complaints:
            policy_ctx = await self._pred_repo.get_complaint_policy_context(comp.complaint_id)
            dcode = (
                policy_ctx.department_code.strip().lower()
                if policy_ctx and policy_ctx.department_code
                else SYNTHETIC_CATEGORY_DEPARTMENT.get(comp.category_code.lower(), "unassigned")
            )
            known_depts.add(dcode)
            cat_dist_by_dept[dcode][comp.category_code.lower()] += 1
            is_open = comp.status in {
                ComplaintStatus.AWAITING_REVIEW,
                ComplaintStatus.UNDER_REVIEW,
            }
            if is_open:
                open_by_dept[dcode] += 1
                if comp.status == ComplaintStatus.AWAITING_REVIEW:
                    pending_by_dept[dcode] += 1
                sla_days = resolve_sla_target_days(
                    comp.category_code,
                    configured_sla_days=policy_ctx.sla_days if policy_ctx else None,
                    fallback_sla_days=float(self._settings.prediction_default_sla_days),
                )
                elapsed = (
                    _ensure_utc(now) - _ensure_utc(comp.created_at)
                ).total_seconds() / 86400.0
                if elapsed > sla_days:
                    overdue_by_dept[dcode] += 1

        for inc in incidents:
            dcode = SYNTHETIC_CATEGORY_DEPARTMENT.get(inc.category_code.lower(), "unassigned")
            inc_count_by_dept[dcode] += 1

        results: list[DepartmentWorkloadMetrics] = []
        for dcode in sorted(known_depts):
            durs = hist_durations_by_dept.get(dcode, [])
            resolved_n = len(durs)
            ranking_ok = resolved_n >= min_dept_samples
            avg_d = round(statistics.fmean(durs), 2) if durs else None
            med_d = round(statistics.median(durs), 2) if durs else None
            breach_rate = (
                round(hist_breaches_by_dept[dcode] / resolved_n, 4) if resolved_n else None
            )

            open_n = open_by_dept[dcode]
            overdue_n = overdue_by_dept[dcode]
            if not ranking_ok and overdue_n == 0 and open_n == 0:
                risk = RiskLevel.INSUFFICIENT_EVIDENCE
                note = (
                    f"Insufficient resolved history ({resolved_n} < {min_dept_samples}); "
                    "department excluded from comparative ranking."
                )
            elif not ranking_ok:
                risk = RiskLevel.MODERATE if overdue_n > 0 else RiskLevel.INSUFFICIENT_EVIDENCE
                note = (
                    f"Active queue observed ({open_n} open), but resolved sample size "
                    f"({resolved_n} < {min_dept_samples}) is insufficient for reliable ranking."
                )
            elif (
                overdue_n > 0
                or open_n >= self._settings.prediction_department_backlog_alert_count
                or (breach_rate is not None and breach_rate >= 0.60)
            ):
                risk = (
                    RiskLevel.CRITICAL
                    if (overdue_n >= 3 or (breach_rate or 0.0) >= 0.75)
                    else RiskLevel.HIGH
                )
                note = f"Evaluated across {resolved_n} resolved historical records."
            elif (
                breach_rate is not None
                and breach_rate >= self._settings.sla_risk_moderate_threshold
            ):
                risk = RiskLevel.MODERATE
                note = f"Evaluated across {resolved_n} resolved historical records."
            else:
                risk = RiskLevel.LOW
                note = f"Evaluated across {resolved_n} resolved historical records."

            results.append(
                DepartmentWorkloadMetrics(
                    department_code=dcode,
                    department_name=dept_names.get(dcode),
                    window_days=win,
                    open_complaints=open_n,
                    pending_complaints=pending_by_dept[dcode],
                    overdue_complaints=overdue_n,
                    historical_total_cases=hist_total_by_dept[dcode],
                    historical_resolved_sample_size=resolved_n,
                    average_resolution_days=avg_d,
                    median_resolution_days=med_d,
                    sla_breach_rate=breach_rate,
                    predicted_workload_risk=risk,
                    ranking_eligible=ranking_ok,
                    sample_sufficiency_note=note,
                    category_distribution=dict(cat_dist_by_dept[dcode]),
                    incident_concentration_count=inc_count_by_dept[dcode],
                )
            )

        # Rank eligible burdened departments first; push ineligible departments to tail fairly.
        results.sort(
            key=lambda d: (
                not d.ranking_eligible,
                -d.overdue_complaints,
                -d.open_complaints,
                d.department_code,
            )
        )
        if department_code is not None:
            dept_norm = department_code.strip().lower()
            results = [d for d in results if d.department_code.lower() == dept_norm]
        return DepartmentAnalyticsReport(
            generated_at=now,
            window_days=win,
            minimum_ranking_sample_size=min_dept_samples,
            departments=tuple(results),
            note=(
                "Departments with fewer than minimum_ranking_sample_size resolved records "
                "carry ranking_eligible=false so sparse queues are not penalized unfairly."
            ),
        )

    async def evaluate_incident_risk(self, incident_id: UUID) -> IncidentRiskAssessment:
        """Compute recurrence/volume/SLA risk assessment for a grouped incident."""
        incident = await self._hist_repo.get_incident(incident_id)
        if incident is None:
            raise NotFoundError(f"Incident '{incident_id}' was not found.")

        now = self._clock.now_utc()
        members = await self._hist_repo.list_incident_complaints(incident_id)
        recent_24h = 0
        recent_7d = 0
        overdue_cnt = 0
        sensitive_flag = False
        sla_days = resolve_sla_target_days(
            incident.category_code,
            fallback_sla_days=float(self._settings.prediction_default_sla_days),
        )

        for _, comp in members:
            rep = _ensure_utc(comp.created_at)
            age_h = (now - rep).total_seconds() / 3600.0
            if age_h <= 24.0:
                recent_24h += 1
            if age_h <= 168.0:
                recent_7d += 1
            is_open = comp.status in {
                ComplaintStatus.AWAITING_REVIEW,
                ComplaintStatus.UNDER_REVIEW,
            }
            if is_open and (age_h / 24.0) > sla_days:
                overdue_cnt += 1
            policy_ctx = await self._pred_repo.get_complaint_policy_context(comp.complaint_id)
            if policy_ctx and policy_ctx.sensitive:
                sensitive_flag = True

        spike = incident.complaint_count >= self._settings.prediction_incident_spike_threshold or (
            recent_24h >= self._settings.prediction_incident_spike_threshold
        )
        if (
            overdue_cnt > 0
            or incident.complaint_count >= self._settings.prediction_incident_spike_threshold + 2
        ):
            risk = RiskLevel.CRITICAL
        elif spike or sensitive_flag:
            risk = RiskLevel.HIGH
        elif incident.complaint_count >= 2:
            risk = RiskLevel.MODERATE
        else:
            risk = RiskLevel.LOW

        summary = (
            f"Incident {incident.incident_reference} ({incident.category_code}) encompasses "
            f"{incident.complaint_count} linked complaint(s) "
            f"({recent_24h} in last 24h, {overdue_cnt} already overdue)."
        )
        return IncidentRiskAssessment(
            incident_id=incident.incident_id,
            incident_reference=incident.incident_reference,
            title=incident.title,
            category_code=incident.category_code,
            locality=incident.locality,
            jurisdiction=incident.jurisdiction,
            status=incident.status.value,
            linked_complaint_count=incident.complaint_count,
            recent_24h_count=recent_24h,
            recent_7d_count=recent_7d,
            overdue_linked_complaints=overdue_cnt,
            sensitive_case_involved=sensitive_flag,
            spike_detected=spike,
            recurrence_risk=risk,
            supporting_evidence={
                "spike_threshold": self._settings.prediction_incident_spike_threshold,
                "sla_target_days": sla_days,
                "linked_count": incident.complaint_count,
                "recent_24h_count": recent_24h,
                "overdue_linked_complaints": overdue_cnt,
            },
            summary=summary,
            evaluated_at=now,
        )
