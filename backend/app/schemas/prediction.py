"""Request and response schemas for Phase 7 SLA predictions, analytics, and recommendations."""

from __future__ import annotations

from datetime import datetime
from typing import Any, Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field

from app.models.enums import ComplaintStatus, UrgencyLevel
from app.models.prediction import (
    DepartmentWorkloadMetrics,
    PredictionStatus,
    ProactiveRecommendationRecord,
    RecommendationStatus,
    RecommendationTargetType,
    RecommendationType,
    RecurrenceTrendItem,
    RiskLevel,
    SLAPredictionRecord,
)
from app.prediction.evaluation.metrics import DriftFeatureReport, ModelDriftReport
from app.prediction.services.recurrence_prediction_service import (
    DepartmentAnalyticsReport,
    IncidentRiskAssessment,
    TrendIntelligenceReport,
)
from app.prediction.services.sla_prediction_service import SLAAnalyticsItem, SLAAnalyticsOverview


class SLAPredictionResponse(BaseModel):
    """Structured SLA resolution forecast and breach-risk output."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    prediction_id: UUID
    complaint_id: str
    prediction_status: PredictionStatus
    predicted_resolution_days: float | None = None
    sla_target_days: float | None = None
    sla_breach_probability: float | None = None
    resolution_within_sla_probability: float | None = None
    risk_level: RiskLevel
    estimated_delay_days: float | None = None
    estimated_delay_range_days: tuple[float, float] | None = None
    is_already_overdue: bool
    is_experimental: bool
    contributing_factors: list[str] = Field(default_factory=list)
    insufficient_data_reason: str | None = None
    model_version: str
    feature_schema_version: str
    prediction_timestamp: datetime
    prediction_note: str

    @classmethod
    def from_record(cls, rec: SLAPredictionRecord) -> SLAPredictionResponse:
        delay_range: tuple[float, float] | None = None
        if (
            rec.estimated_delay_range_min_days is not None
            and rec.estimated_delay_range_max_days is not None
        ):
            delay_range = (
                rec.estimated_delay_range_min_days,
                rec.estimated_delay_range_max_days,
            )
        return cls(
            prediction_id=rec.id,
            complaint_id=rec.complaint_id,
            prediction_status=rec.prediction_status,
            predicted_resolution_days=rec.predicted_resolution_days,
            sla_target_days=rec.sla_target_days,
            sla_breach_probability=rec.sla_breach_probability,
            resolution_within_sla_probability=rec.resolution_within_sla_probability,
            risk_level=rec.risk_level,
            estimated_delay_days=rec.estimated_delay_days,
            estimated_delay_range_days=delay_range,
            is_already_overdue=rec.is_already_overdue,
            is_experimental=rec.is_experimental,
            contributing_factors=list(rec.contributing_factors),
            insufficient_data_reason=rec.insufficient_data_reason,
            model_version=rec.model_version,
            feature_schema_version=rec.feature_schema_version,
            prediction_timestamp=rec.prediction_timestamp,
            prediction_note=rec.prediction_note,
        )


class SLAAnalyticsItemResponse(BaseModel):
    """Compact complaint SLA overview item separating actual overdue state vs prediction."""

    complaint_id: str
    category_code: str
    status: ComplaintStatus
    urgency: UrgencyLevel
    sla_target_days: float
    elapsed_days: float
    hours_remaining: float
    is_already_overdue: bool
    is_approaching_deadline: bool
    prediction: SLAPredictionResponse

    @classmethod
    def from_item(cls, item: SLAAnalyticsItem) -> SLAAnalyticsItemResponse:
        return cls(
            complaint_id=item.complaint_id,
            category_code=item.category_code,
            status=item.status,
            urgency=item.urgency,
            sla_target_days=item.sla_target_days,
            elapsed_days=item.elapsed_days,
            hours_remaining=item.hours_remaining,
            is_already_overdue=item.is_already_overdue,
            is_approaching_deadline=item.is_approaching_deadline,
            prediction=SLAPredictionResponse.from_record(item.prediction),
        )


class SLAAnalyticsOverviewResponse(BaseModel):
    """Response for GET /api/v1/analytics/sla."""

    generated_at: datetime
    active_model_version: str
    is_experimental: bool
    total_active_complaints: int
    already_overdue_count: int
    approaching_sla_deadline_count: int
    likely_to_breach_count: int
    insufficient_data_count: int
    risk_distribution: dict[str, int]
    items: list[SLAAnalyticsItemResponse]
    note: str

    @classmethod
    def from_overview(cls, src: SLAAnalyticsOverview) -> SLAAnalyticsOverviewResponse:
        return cls(
            generated_at=src.generated_at,
            active_model_version=src.active_model_version,
            is_experimental=src.is_experimental,
            total_active_complaints=src.total_active_complaints,
            already_overdue_count=src.already_overdue_count,
            approaching_sla_deadline_count=src.approaching_sla_deadline_count,
            likely_to_breach_count=src.likely_to_breach_count,
            insufficient_data_count=src.insufficient_data_count,
            risk_distribution=src.risk_distribution,
            items=[SLAAnalyticsItemResponse.from_item(i) for i in src.items],
            note=src.note,
        )


class DepartmentAnalyticsResponse(BaseModel):
    """Response for GET /api/v1/analytics/departments."""

    generated_at: datetime
    window_days: int
    minimum_ranking_sample_size: int
    departments: list[DepartmentWorkloadMetrics]
    note: str

    @classmethod
    def from_report(cls, rep: DepartmentAnalyticsReport) -> DepartmentAnalyticsResponse:
        return cls(
            generated_at=rep.generated_at,
            window_days=rep.window_days,
            minimum_ranking_sample_size=rep.minimum_ranking_sample_size,
            departments=list(rep.departments),
            note=rep.note,
        )


class TrendIntelligenceResponse(BaseModel):
    """Response for GET /api/v1/analytics/trends."""

    generated_at: datetime
    window_days: int
    total_recent_observations: int
    total_previous_observations: int
    sufficient_data: bool
    trends: list[RecurrenceTrendItem]
    limitations: list[str]

    @classmethod
    def from_report(cls, rep: TrendIntelligenceReport) -> TrendIntelligenceResponse:
        return cls(
            generated_at=rep.generated_at,
            window_days=rep.window_days,
            total_recent_observations=rep.total_recent_observations,
            total_previous_observations=rep.total_previous_observations,
            sufficient_data=rep.sufficient_data,
            trends=list(rep.trends),
            limitations=list(rep.limitations),
        )


class IncidentRiskResponse(BaseModel):
    """Response for GET /api/v1/incidents/{incident_id}/risk."""

    incident_id: UUID
    incident_reference: str
    title: str
    category_code: str
    locality: str | None = None
    jurisdiction: str
    status: str
    linked_complaint_count: int
    recent_24h_count: int
    recent_7d_count: int
    overdue_linked_complaints: int
    sensitive_case_involved: bool
    spike_detected: bool
    recurrence_risk: RiskLevel
    supporting_evidence: dict[str, Any]
    summary: str
    evaluated_at: datetime

    @classmethod
    def from_assessment(cls, ass: IncidentRiskAssessment) -> IncidentRiskResponse:
        return cls(**ass.model_dump())


class ModelDriftResponse(BaseModel):
    """Response for GET /api/v1/analytics/drift."""

    model_version: str
    sample_count: int
    minimum_required_samples: int
    sufficient_samples: bool
    overall_status: str
    feature_reports: list[DriftFeatureReport]
    note: str

    @classmethod
    def from_report(cls, rep: ModelDriftReport) -> ModelDriftResponse:
        return cls(
            model_version=rep.model_version,
            sample_count=rep.sample_count,
            minimum_required_samples=rep.minimum_required_samples,
            sufficient_samples=rep.sufficient_samples,
            overall_status=rep.overall_status,
            feature_reports=list(rep.feature_reports),
            note=rep.note,
        )


class ProactiveRecommendationResponse(BaseModel):
    """Serialized proactive intervention recommendation requiring human approval."""

    recommendation_id: UUID
    recommendation_type: RecommendationType
    target_type: RecommendationTargetType
    target_id: str
    complaint_id: str | None = None
    department_code: str | None = None
    incident_id: UUID | None = None
    risk_level: RiskLevel
    title: str
    reason: str
    supporting_evidence: dict[str, Any]
    requires_human_authorization: bool
    status: RecommendationStatus
    reviewed_by_actor_id: str | None = None
    review_notes: str | None = None
    reviewed_at: datetime | None = None
    source_component: str
    model_version: str | None = None
    created_at: datetime
    updated_at: datetime

    @classmethod
    def from_record(cls, rec: ProactiveRecommendationRecord) -> ProactiveRecommendationResponse:
        return cls(**rec.model_dump())


class ProactiveRecommendationListResponse(BaseModel):
    """Paginated recommendation queue response."""

    items: list[ProactiveRecommendationResponse]
    limit: int
    offset: int


class RecommendationReviewRequest(BaseModel):
    """Authorized staff decision reviewing a pending proactive recommendation."""

    model_config = ConfigDict(extra="forbid")

    decision: Literal["approved", "rejected", "dismissed"]
    review_notes: str | None = Field(default=None, max_length=1000)
