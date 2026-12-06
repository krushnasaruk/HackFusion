"""RBAC-protected Phase 7 predictive analytics and proactive recommendation endpoints."""

from __future__ import annotations

from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, Query, Request

from app.api.dependencies import (
    get_prioritization_service,
    get_realtime_broker,
    get_recurrence_prediction_service,
    get_sla_prediction_service,
    require_roles,
)
from app.core.logging import request_id_var
from app.core.security import ActorContext
from app.models.enums import Role
from app.models.prediction import RecommendationStatus, RecommendationTargetType, RiskLevel
from app.prediction.services.prioritization_service import PrioritizationService
from app.prediction.services.recurrence_prediction_service import RecurrencePredictionService
from app.prediction.services.sla_prediction_service import SLAPredictionService
from app.realtime.broker import RealtimeEventBroker
from app.schemas.prediction import (
    DepartmentAnalyticsResponse,
    ModelDriftResponse,
    ProactiveRecommendationListResponse,
    ProactiveRecommendationResponse,
    RecommendationReviewRequest,
    SLAAnalyticsOverviewResponse,
    TrendIntelligenceResponse,
)

analytics_router = APIRouter(prefix="/analytics", tags=["predictive-analytics"])
recommendations_router = APIRouter(prefix="/recommendations", tags=["proactive-recommendations"])


def _caller_department_scope(actor: ActorContext) -> str | None:
    if actor.role in {Role.OFFICER, Role.SUPERVISOR} and actor.department_code:
        return actor.department_code.strip().lower()
    return None


@analytics_router.get("/sla", response_model=SLAAnalyticsOverviewResponse)
async def get_sla_analytics(
    actor: Annotated[
        ActorContext,
        Depends(require_roles(Role.OFFICER, Role.SUPERVISOR, Role.ADMIN)),
    ],
    sla_service: Annotated[SLAPredictionService, Depends(get_sla_prediction_service)],
    limit: Annotated[int, Query(ge=1, le=500)] = 100,
) -> SLAAnalyticsOverviewResponse:
    """Return active grievance SLA overview distinguishing overdue state vs prediction."""
    overview = await sla_service.get_sla_analytics_overview(
        actor_id=actor.actor_id,
        department_code=_caller_department_scope(actor),
        limit=limit,
    )
    return SLAAnalyticsOverviewResponse.from_overview(overview)


@analytics_router.get("/departments", response_model=DepartmentAnalyticsResponse)
async def get_department_analytics(
    actor: Annotated[
        ActorContext,
        Depends(require_roles(Role.OFFICER, Role.SUPERVISOR, Role.ADMIN)),
    ],
    recurrence_service: Annotated[
        RecurrencePredictionService, Depends(get_recurrence_prediction_service)
    ],
    window_days: Annotated[int | None, Query(ge=1, le=365)] = None,
) -> DepartmentAnalyticsResponse:
    """Return department workload metrics with explicit sample-size sufficiency gates."""
    report = await recurrence_service.analyze_departments(
        window_days=window_days,
        department_code=_caller_department_scope(actor),
    )
    return DepartmentAnalyticsResponse.from_report(report)


@analytics_router.get("/trends", response_model=TrendIntelligenceResponse)
async def get_trend_analytics(
    actor: Annotated[
        ActorContext,
        Depends(require_roles(Role.OFFICER, Role.SUPERVISOR, Role.ADMIN)),
    ],
    recurrence_service: Annotated[
        RecurrencePredictionService, Depends(get_recurrence_prediction_service)
    ],
    window_days: Annotated[int | None, Query(ge=1, le=365)] = None,
    min_samples: Annotated[int, Query(ge=2, le=100)] = 3,
) -> TrendIntelligenceResponse:
    """Return explainable locality and category recurrence trends."""
    report = await recurrence_service.analyze_trends(
        window_days=window_days,
        min_samples=min_samples,
        department_code=_caller_department_scope(actor),
    )
    return TrendIntelligenceResponse.from_report(report)


@analytics_router.get("/drift", response_model=ModelDriftResponse)
async def get_model_drift(
    actor: Annotated[
        ActorContext,
        Depends(require_roles(Role.SUPERVISOR, Role.ADMIN)),
    ],
    sla_service: Annotated[SLAPredictionService, Depends(get_sla_prediction_service)],
    minimum_samples: Annotated[int, Query(ge=5, le=500)] = 20,
) -> ModelDriftResponse:
    """Return PSI distribution-drift monitoring summary for supervisory/admin oversight."""
    report = await sla_service.evaluate_drift_snapshot(
        minimum_samples=minimum_samples,
        department_code=_caller_department_scope(actor),
    )
    return ModelDriftResponse.from_report(report)


@recommendations_router.get("", response_model=ProactiveRecommendationListResponse)
async def list_recommendations(
    request: Request,
    actor: Annotated[
        ActorContext,
        Depends(require_roles(Role.OFFICER, Role.SUPERVISOR, Role.ADMIN)),
    ],
    prio_service: Annotated[PrioritizationService, Depends(get_prioritization_service)],
    status: Annotated[RecommendationStatus | None, Query()] = None,
    risk_level: Annotated[RiskLevel | None, Query()] = None,
    target_type: Annotated[RecommendationTargetType | None, Query()] = None,
    refresh: Annotated[bool, Query()] = False,
    limit: Annotated[int, Query(ge=1, le=200)] = 50,
    offset: Annotated[int, Query(ge=0)] = 0,
) -> ProactiveRecommendationListResponse:
    """List proactive officer-assistive escalation recommendations."""
    dept_scope = _caller_department_scope(actor)
    if refresh:
        req_id = getattr(request.state, "request_id", None) or request_id_var.get()
        await prio_service.refresh_recommendations(
            actor_id=actor.actor_id,
            department_code=dept_scope,
            request_id=req_id,
        )
    rows = await prio_service.list_recommendations(
        status=status,
        risk_level=risk_level,
        target_type=target_type,
        department_code=dept_scope,
        limit=limit,
        offset=offset,
    )
    return ProactiveRecommendationListResponse(
        items=[ProactiveRecommendationResponse.from_record(r) for r in rows],
        limit=limit,
        offset=offset,
    )


@recommendations_router.post("/refresh", response_model=ProactiveRecommendationListResponse)
async def refresh_recommendations(
    request: Request,
    actor: Annotated[
        ActorContext,
        Depends(require_roles(Role.OFFICER, Role.SUPERVISOR, Role.ADMIN)),
    ],
    prio_service: Annotated[PrioritizationService, Depends(get_prioritization_service)],
) -> ProactiveRecommendationListResponse:
    """Evaluate proactive prioritization rules and enqueue human-review recommendations."""
    req_id = getattr(request.state, "request_id", None) or request_id_var.get()
    rows = await prio_service.refresh_recommendations(
        actor_id=actor.actor_id,
        department_code=_caller_department_scope(actor),
        request_id=req_id,
    )
    return ProactiveRecommendationListResponse(
        items=[ProactiveRecommendationResponse.from_record(r) for r in rows],
        limit=len(rows),
        offset=0,
    )


@recommendations_router.post(
    "/{recommendation_id}/review",
    response_model=ProactiveRecommendationResponse,
)
async def review_recommendation(
    recommendation_id: UUID,
    payload: RecommendationReviewRequest,
    request: Request,
    actor: Annotated[
        ActorContext,
        Depends(require_roles(Role.OFFICER, Role.SUPERVISOR, Role.ADMIN)),
    ],
    prio_service: Annotated[PrioritizationService, Depends(get_prioritization_service)],
    realtime_broker: Annotated[RealtimeEventBroker, Depends(get_realtime_broker)],
) -> ProactiveRecommendationResponse:
    """Authorize, reject, or dismiss a proactive recommendation with full audit trail."""
    req_id = getattr(request.state, "request_id", None) or request_id_var.get()
    updated = await prio_service.review_recommendation(
        recommendation_id,
        decision=payload.decision,
        actor_id=actor.actor_id,
        actor_role=actor.role,
        caller_department_code=(
            actor.department_code
            if actor.role in {Role.OFFICER, Role.SUPERVISOR} and actor.department_code
            else None
        ),
        review_notes=payload.review_notes,
        request_id=req_id,
    )
    await realtime_broker.publish(
        event_type="recommendation.updated",
        complaint_id=updated.complaint_id,
        department_code=updated.department_code,
        incident_id=str(updated.incident_id) if updated.incident_id else None,
        target_roles=(Role.OFFICER, Role.SUPERVISOR, Role.ADMIN),
        payload={
            "recommendation_id": str(updated.recommendation_id),
            "status": updated.status.value,
            "risk_level": updated.risk_level.value,
        },
    )
    return ProactiveRecommendationResponse.from_record(updated)
