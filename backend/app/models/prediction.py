"""Domain models and safety invariants for Phase 7 predictive intelligence and escalation."""

from __future__ import annotations

import math
from datetime import UTC, datetime
from enum import StrEnum
from typing import Any
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

FEATURE_SCHEMA_VERSION = "feat-schema-1.0"

# Privacy and bias guard: identifiers, demographics, and raw complaint text must never
# enter ML feature vectors or stored feature snapshots.
FORBIDDEN_PII_FEATURE_KEYS: frozenset[str] = frozenset(
    {
        "complaint_id",
        "channel_user_ref",
        "channel_user_key",
        "student_id",
        "email",
        "phone",
        "name",
        "description",
        "raw_text",
        "gender",
        "caste",
        "religion",
        "protected_identity_preview",
        "actor_id",
    }
)


class RiskLevel(StrEnum):
    """Configurable SLA risk classification bands."""

    LOW = "low"
    MODERATE = "moderate"
    HIGH = "high"
    CRITICAL = "critical"
    INSUFFICIENT_EVIDENCE = "insufficient_evidence"


class PredictionStatus(StrEnum):
    """Execution status of an SLA prediction call."""

    COMPLETED = "completed"
    INSUFFICIENT_DATA = "insufficient_data"
    UNAVAILABLE = "unavailable"


class RecommendationType(StrEnum):
    """Permitted proactive officer-assistive escalation recommendation types."""

    PRIORITY_REVIEW = "priority_review"
    SUPERVISOR_NOTIFICATION = "supervisor_notification"
    DEPARTMENT_WORKLOAD_REVIEW = "department_workload_review"
    INCIDENT_INVESTIGATION = "incident_investigation"
    HUMAN_FOLLOW_UP = "human_follow_up"
    SLA_RISK_MONITORING = "sla_risk_monitoring"


class RecommendationTargetType(StrEnum):
    """Subject type targeted by a proactive recommendation."""

    COMPLAINT = "complaint"
    DEPARTMENT = "department"
    INCIDENT = "incident"
    LOCALITY = "locality"


class RecommendationStatus(StrEnum):
    """Human authorization lifecycle states for proactive recommendations."""

    PENDING_REVIEW = "pending_review"
    APPROVED = "approved"
    REJECTED = "rejected"
    DISMISSED = "dismissed"


class ModelDatasetOrigin(StrEnum):
    """Origin classification enforcing honest experimental labeling for synthetic data."""

    SYNTHETIC = "synthetic"
    INSTITUTIONAL = "institutional"
    MIXED = "mixed"


def _ensure_utc(dt: datetime) -> datetime:
    if dt.tzinfo is None or dt.utcoffset() is None:
        raise ValueError("Timestamp must be timezone-aware.")
    return dt.astimezone(UTC)


def _ensure_optional_utc(dt: datetime | None) -> datetime | None:
    return None if dt is None else _ensure_utc(dt)


def validate_no_pii_features(mapping: dict[str, Any]) -> dict[str, Any]:
    """Reject forbidden identity/PII keys from feature dictionaries."""
    forbidden_found = sorted(k for k in mapping if k.lower() in FORBIDDEN_PII_FEATURE_KEYS)
    if forbidden_found:
        raise ValueError(
            f"Feature vector contains forbidden identifier/PII keys: {forbidden_found}"
        )
    return mapping


class FeatureVectorSnapshot(BaseModel):
    """Structured, bias-safe tabular features extracted point-in-time for SLA prediction."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    feature_schema_version: str = FEATURE_SCHEMA_VERSION
    category_code: str
    subcategory_code: str | None = None
    department_code: str | None = None
    jurisdiction: str | None = None
    taluka: str | None = None
    urgency: str = "normal"
    submission_hour: int = Field(ge=0, le=23)
    submission_day_of_week: int = Field(ge=0, le=6)
    is_weekend: bool
    complaint_age_days: float = Field(ge=0.0)
    sla_target_days: float = Field(gt=0.0)
    historical_category_sample_count: int = Field(ge=0)
    historical_department_sample_count: int = Field(ge=0)
    historical_total_sample_count: int = Field(ge=0)
    historical_median_resolution_days: float | None = Field(default=None, ge=0.0)
    historical_mean_resolution_days: float | None = Field(default=None, ge=0.0)
    historical_breach_rate: float | None = Field(default=None, ge=0.0, le=1.0)
    department_open_backlog: int = Field(ge=0)
    category_recent_30d_count: int = Field(ge=0)
    locality_recurrence_count: int = Field(ge=0)
    incident_complaint_count: int = Field(ge=0)
    has_missing_department: bool = False
    has_missing_historical_stats: bool = False

    def to_model_features(self) -> dict[str, Any]:
        """Convert into flat vectorizer-ready non-PII dictionary."""
        raw: dict[str, Any] = {
            "category_code": self.category_code,
            "subcategory_code": self.subcategory_code or "__missing__",
            "department_code": self.department_code or "__missing__",
            "jurisdiction": self.jurisdiction or "__missing__",
            "taluka": self.taluka or "__missing__",
            "urgency": self.urgency,
            "submission_hour_sin": round(math.sin(2.0 * math.pi * self.submission_hour / 24.0), 6),
            "submission_hour_cos": round(math.cos(2.0 * math.pi * self.submission_hour / 24.0), 6),
            "submission_dow_sin": round(
                math.sin(2.0 * math.pi * self.submission_day_of_week / 7.0), 6
            ),
            "submission_dow_cos": round(
                math.cos(2.0 * math.pi * self.submission_day_of_week / 7.0), 6
            ),
            "is_weekend": float(self.is_weekend),
            "complaint_age_days": round(self.complaint_age_days, 4),
            "sla_target_days": round(self.sla_target_days, 4),
            "historical_category_sample_count": float(self.historical_category_sample_count),
            "historical_department_sample_count": float(self.historical_department_sample_count),
            "historical_median_resolution_days": (
                self.historical_median_resolution_days
                if self.historical_median_resolution_days is not None
                else float("nan")
            ),
            "historical_mean_resolution_days": (
                self.historical_mean_resolution_days
                if self.historical_mean_resolution_days is not None
                else float("nan")
            ),
            "historical_breach_rate": (
                self.historical_breach_rate
                if self.historical_breach_rate is not None
                else float("nan")
            ),
            "department_open_backlog": float(self.department_open_backlog),
            "category_recent_30d_count": float(self.category_recent_30d_count),
            "locality_recurrence_count": float(self.locality_recurrence_count),
            "incident_complaint_count": float(self.incident_complaint_count),
        }
        validate_no_pii_features(raw)
        return raw

    def to_safe_snapshot(self) -> dict[str, Any]:
        """Return JSON-serializable non-NaN snapshot suitable for DB/audit inspection."""
        data = self.model_dump(mode="json")
        validate_no_pii_features(data)
        return data


class CalibrationBinSummary(BaseModel):
    """Reliability diagram bin summary comparing predicted probability vs empirical rate."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    bin_lower: float
    bin_upper: float
    sample_count: int = Field(ge=0)
    mean_predicted_prob: float | None = None
    empirical_positive_rate: float | None = None


class ModelCandidateMetrics(BaseModel):
    """Evaluation metrics for a regression+classification baseline or ML candidate."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    model_family: str
    split_name: str
    sample_count: int = Field(ge=0)
    mae_days: float = Field(ge=0.0)
    rmse_days: float = Field(ge=0.0)
    precision: float = Field(ge=0.0, le=1.0)
    recall: float = Field(ge=0.0, le=1.0)
    f1_score: float = Field(ge=0.0, le=1.0)
    roc_auc: float | None = Field(default=None, ge=0.0, le=1.0)
    brier_score: float = Field(ge=0.0, le=1.0)
    expected_calibration_error: float = Field(ge=0.0, le=1.0)
    calibration_bins: tuple[CalibrationBinSummary, ...] = ()


class PredictiveModelRunRecord(BaseModel):
    """Versioned trained model metadata persisted in predictive_model_runs."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    id: UUID
    model_version: str
    model_family: str
    feature_schema_version: str
    training_dataset_version: str
    dataset_origin: ModelDatasetOrigin
    is_experimental: bool = True
    artifact_path: str | None = None
    artifact_checksum_sha256: str
    train_sample_count: int = Field(ge=0)
    validation_sample_count: int = Field(ge=0)
    test_sample_count: int = Field(ge=0)
    metrics: dict[str, Any] = Field(default_factory=dict)
    training_config: dict[str, Any] = Field(default_factory=dict)
    is_active: bool = False
    trained_by: str
    created_at: datetime

    @field_validator("created_at")
    @classmethod
    def _val_created_at(cls, value: datetime) -> datetime:
        return _ensure_utc(value)


class SLAPredictionRecord(BaseModel):
    """Versioned SLA duration and breach-risk prediction distinguishing predicted vs actual."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    id: UUID
    complaint_id: str
    model_version: str
    feature_schema_version: str
    prediction_status: PredictionStatus
    is_experimental: bool = True
    # Fact vs Forecast guard: indicates whether the grievance has already passed its SLA target.
    is_already_overdue: bool = False
    predicted_resolution_days: float | None = Field(default=None, ge=0.0)
    sla_target_days: float | None = Field(default=None, gt=0.0)
    sla_breach_probability: float | None = Field(default=None, ge=0.0, le=1.0)
    resolution_within_sla_probability: float | None = Field(default=None, ge=0.0, le=1.0)
    estimated_delay_days: float | None = Field(default=None, ge=0.0)
    estimated_delay_range_min_days: float | None = Field(default=None, ge=0.0)
    estimated_delay_range_max_days: float | None = Field(default=None, ge=0.0)
    risk_level: RiskLevel
    contributing_factors: tuple[str, ...] = ()
    feature_snapshot: dict[str, Any] = Field(default_factory=dict)
    insufficient_data_reason: str | None = None
    requested_by_actor_id: str
    prediction_timestamp: datetime
    prediction_note: str = (
        "Advisory predictive estimate only; never an actual SLA breach or automated decision."
    )

    @field_validator("prediction_timestamp")
    @classmethod
    def _val_ts(cls, value: datetime) -> datetime:
        return _ensure_utc(value)


class ProactiveRecommendationRecord(BaseModel):
    """Human-authorized proactive intervention recommendation grounded in rules and evidence."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    recommendation_id: UUID
    recommendation_type: RecommendationType
    target_type: RecommendationTargetType
    target_id: str
    complaint_id: str | None = None
    department_code: str | None = None
    incident_id: UUID | None = None
    risk_level: RiskLevel
    title: str
    reason: str = Field(min_length=5)
    supporting_evidence: dict[str, Any] = Field(default_factory=dict)
    requires_human_authorization: bool = True
    status: RecommendationStatus = RecommendationStatus.PENDING_REVIEW
    reviewed_by_actor_id: str | None = None
    review_notes: str | None = None
    reviewed_at: datetime | None = None
    source_component: str
    model_version: str | None = None
    created_at: datetime
    updated_at: datetime

    @field_validator("created_at", "updated_at")
    @classmethod
    def _val_req_ts(cls, value: datetime) -> datetime:
        return _ensure_utc(value)

    @field_validator("reviewed_at")
    @classmethod
    def _val_rev_ts(cls, value: datetime | None) -> datetime | None:
        return _ensure_optional_utc(value)

    @model_validator(mode="after")
    def _enforce_human_authorization(self) -> ProactiveRecommendationRecord:
        if not self.requires_human_authorization:
            raise ValueError("Proactive recommendations must always require human authorization.")
        return self


class RecurrenceTrendItem(BaseModel):
    """Explainable recurrence/trend aggregate grounded strictly in observed cases."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    trend_type: str
    subject_key: str
    category_code: str
    locality: str | None = None
    jurisdiction: str | None = None
    window_days: int = Field(ge=1)
    recent_count: int = Field(ge=0)
    previous_count: int = Field(ge=0)
    post_resolution_repeat_count: int = Field(ge=0)
    growth_ratio: float | None = None
    sufficient_evidence: bool
    summary: str
    limitations: tuple[str, ...] = ()


class DepartmentWorkloadMetrics(BaseModel):
    """Statistical workload and SLA performance summary for an institutional department."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    department_code: str
    department_name: str | None = None
    window_days: int = Field(ge=1)
    open_complaints: int = Field(ge=0)
    pending_complaints: int = Field(ge=0)
    overdue_complaints: int = Field(ge=0)
    historical_total_cases: int = Field(ge=0)
    historical_resolved_sample_size: int = Field(ge=0)
    average_resolution_days: float | None = None
    median_resolution_days: float | None = None
    sla_breach_rate: float | None = Field(default=None, ge=0.0, le=1.0)
    predicted_workload_risk: RiskLevel
    ranking_eligible: bool
    sample_sufficiency_note: str
    category_distribution: dict[str, int] = Field(default_factory=dict)
    incident_concentration_count: int = Field(ge=0)
