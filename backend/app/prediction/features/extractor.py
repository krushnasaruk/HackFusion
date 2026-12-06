"""Deterministic, leak-free point-in-time feature extraction for SLA risk modeling."""

from __future__ import annotations

import statistics
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

from app.models.historical import HistoricalCaseRecord, ResolutionStatus
from app.models.prediction import FEATURE_SCHEMA_VERSION, FeatureVectorSnapshot

# Default category SLA targets used only when master-data SLA mappings are absent.
CATEGORY_DEFAULT_SLA_DAYS: dict[str, float] = {
    "synthetic_campus_safety": 3.0,
    "synthetic_water_supply": 5.0,
    "synthetic_hostel_maintenance": 5.0,
    "synthetic_sanitation": 6.0,
    "synthetic_roads_infrastructure": 7.0,
    "synthetic_academic_admin": 6.0,
    "campus_safety": 3.0,
    "water_supply": 5.0,
    "hostel_dining": 5.0,
    "facilities_maintenance": 6.0,
    "academic_support": 6.0,
    "administration_records": 7.0,
}

# Mapping used when master data does not store category->department pairs (synthetic benchmark).
SYNTHETIC_CATEGORY_DEPARTMENT: dict[str, str] = {
    "synthetic_water_supply": "synth_dept_water",
    "synthetic_sanitation": "synth_dept_sanitation",
    "synthetic_hostel_maintenance": "synth_dept_hostel",
    "synthetic_roads_infrastructure": "synth_dept_roads",
    "synthetic_campus_safety": "synth_dept_safety",
    "synthetic_academic_admin": "synth_dept_admin",
}


def resolve_sla_target_days(
    category_code: str,
    *,
    configured_sla_days: int | float | None = None,
    fallback_sla_days: int | float = 7.0,
) -> float:
    """Resolve deterministic SLA target days for a grievance category."""
    if configured_sla_days is not None and configured_sla_days > 0:
        return float(configured_sla_days)
    normalized = category_code.strip().lower()
    if normalized in CATEGORY_DEFAULT_SLA_DAYS:
        return CATEGORY_DEFAULT_SLA_DAYS[normalized]
    return float(max(1.0, fallback_sla_days))


def _ensure_utc(dt: datetime) -> datetime:
    if dt.tzinfo is None or dt.utcoffset() is None:
        return dt.replace(tzinfo=UTC)
    return dt.astimezone(UTC)


@dataclass(frozen=True, slots=True)
class ObservationInput:
    """Minimal leak-free observation record (intentionally excludes raw identity or prose)."""

    category_code: str
    subcategory_code: str | None
    department_code: str | None
    jurisdiction: str | None
    taluka: str | None
    locality: str | None
    urgency: str
    reported_at: datetime
    sla_target_days: float
    incident_complaint_count: int = 0


def _historical_resolution_days(record: HistoricalCaseRecord) -> float | None:
    if record.resolved_at is None:
        return None
    delta = (_ensure_utc(record.resolved_at) - _ensure_utc(record.reported_at)).total_seconds()
    return max(0.0, delta / 86400.0)


def extract_point_in_time_features(
    target: ObservationInput,
    *,
    historical_cases: Sequence[HistoricalCaseRecord],
    active_department_backlog: int = 0,
    reference_time: datetime | None = None,
    category_sla_overrides: dict[str, float] | None = None,
    fallback_sla_days: float = 7.0,
) -> FeatureVectorSnapshot:
    """Extract non-PII tabular features strictly using observations before cutoff_time.

    When evaluating historical cases for training, pass `reference_time=target.reported_at`
    so resolved durations from future cases never leak into training features.
    """
    cutoff = _ensure_utc(reference_time if reference_time is not None else target.reported_at)
    reported = _ensure_utc(target.reported_at)
    age_days = max(0.0, (cutoff - reported).total_seconds() / 86400.0)
    window_30d_start = cutoff - timedelta(days=30)

    cat_norm = target.category_code.strip().lower()
    dept_norm = target.department_code.strip().lower() if target.department_code else None
    loc_norm = target.locality.strip().lower() if target.locality else None

    cat_durations: list[float] = []
    dept_durations: list[float] = []
    global_durations: list[float] = []
    cat_breaches = 0
    hist_pending_for_dept = 0
    recent_cat_30d = 0
    locality_recurrence = 0

    for hist in historical_cases:
        hist_rep = _ensure_utc(hist.reported_at)
        if hist_rep >= cutoff:
            # Strict point-in-time boundary: future observations are completely invisible.
            continue

        hist_cat = hist.category_code.strip().lower()
        hist_dept = hist.department_code.strip().lower() if hist.department_code else None
        hist_loc = hist.locality.strip().lower() if hist.locality else None

        if hist_cat == cat_norm and hist_rep >= window_30d_start:
            recent_cat_30d += 1

        if (
            loc_norm
            and hist_loc == loc_norm
            and hist_cat == cat_norm
            and hist_rep >= cutoff - timedelta(days=90)
        ):
            locality_recurrence += 1

        # Pending case at cutoff_time contributes to point-in-time unresolved backlog.
        is_resolved_before_cutoff = (
            hist.resolved_at is not None
            and _ensure_utc(hist.resolved_at) <= cutoff
            and hist.resolution_status in {ResolutionStatus.RESOLVED, ResolutionStatus.CLOSED}
        )
        if not is_resolved_before_cutoff:
            if (dept_norm and hist_dept == dept_norm) or (not dept_norm and hist_cat == cat_norm):
                hist_pending_for_dept += 1
            continue

        dur = _historical_resolution_days(hist)
        if dur is None:
            continue

        global_durations.append(dur)
        if hist_cat == cat_norm:
            cat_durations.append(dur)
            override_sla = (
                category_sla_overrides.get(hist_cat) if category_sla_overrides is not None else None
            )
            hist_sla = resolve_sla_target_days(
                hist_cat,
                configured_sla_days=override_sla,
                fallback_sla_days=fallback_sla_days,
            )
            if dur > hist_sla:
                cat_breaches += 1
        if dept_norm and hist_dept == dept_norm:
            dept_durations.append(dur)

    sample_durations = cat_durations or dept_durations or global_durations
    median_days = round(statistics.median(sample_durations), 4) if sample_durations else None
    mean_days = round(statistics.fmean(sample_durations), 4) if sample_durations else None
    breach_rate = round(cat_breaches / len(cat_durations), 4) if cat_durations else None

    effective_backlog = max(active_department_backlog, hist_pending_for_dept)

    return FeatureVectorSnapshot(
        feature_schema_version=FEATURE_SCHEMA_VERSION,
        category_code=cat_norm,
        subcategory_code=target.subcategory_code.strip().lower()
        if target.subcategory_code
        else None,
        department_code=dept_norm,
        jurisdiction=target.jurisdiction.strip() if target.jurisdiction else None,
        taluka=target.taluka.strip() if target.taluka else None,
        urgency=target.urgency.strip().lower() or "normal",
        submission_hour=reported.hour,
        submission_day_of_week=reported.weekday(),
        is_weekend=reported.weekday() >= 5,
        complaint_age_days=round(age_days, 4),
        sla_target_days=round(float(target.sla_target_days), 4),
        historical_category_sample_count=len(cat_durations),
        historical_department_sample_count=len(dept_durations),
        historical_total_sample_count=len(global_durations),
        historical_median_resolution_days=median_days,
        historical_mean_resolution_days=mean_days,
        historical_breach_rate=breach_rate,
        department_open_backlog=effective_backlog,
        category_recent_30d_count=recent_cat_30d,
        locality_recurrence_count=locality_recurrence,
        incident_complaint_count=max(0, target.incident_complaint_count),
        has_missing_department=dept_norm is None,
        has_missing_historical_stats=len(sample_durations) == 0,
    )
