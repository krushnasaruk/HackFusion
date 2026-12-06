"""Versioned deterministic policy evaluation and decision-history endpoints."""

from __future__ import annotations

from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, Query, Request, status

from app.api.dependencies import get_policy_service, require_roles
from app.core.errors import AuthorizationError
from app.core.logging import request_id_var
from app.core.security import ActorContext, mask_identifier
from app.models.enums import ActorType, Role
from app.policy.models import PolicyEvaluationInput
from app.schemas.policy import (
    PolicyDecisionResponse,
    PolicyEvaluateRequest,
    PolicyVersionCreateRequest,
    PolicyVersionListResponse,
    PolicyVersionResponse,
)
from app.services.policy_service import PolicyService

router = APIRouter(prefix="/policy", tags=["policy"])


@router.post("/evaluate", response_model=PolicyDecisionResponse)
async def evaluate_policy(
    payload: PolicyEvaluateRequest,
    request: Request,
    actor: Annotated[
        ActorContext,
        Depends(require_roles(Role.OFFICER, Role.SUPERVISOR, Role.ADMIN, Role.AI_SYSTEM)),
    ],
    policy_service: Annotated[PolicyService, Depends(get_policy_service)],
) -> PolicyDecisionResponse:
    """Deterministically evaluate policy rules and record an immutable audit trail."""
    if payload.complaint_id is not None and actor.role == Role.OFFICER:
        raise AuthorizationError(
            "Officers cannot re-evaluate policy decisions for existing complaints."
        )
    req_id = getattr(request.state, "request_id", None) or request_id_var.get()
    req_actor_type = ActorType.AI_SYSTEM if actor.role == Role.AI_SYSTEM else ActorType.USER
    comp_id = (
        payload.requesting_component_id or actor.actor_id
        if actor.role == Role.AI_SYSTEM
        else payload.requesting_component_id
    )
    decision = await policy_service.evaluate(
        PolicyEvaluationInput(
            complaint_id=payload.complaint_id,
            category_code=payload.category_code,
            subcategory_code=payload.subcategory_code,
            jurisdiction=payload.jurisdiction,
            taluka=payload.taluka,
            classification_confidence=payload.classification_confidence,
            requested_by_actor_id=actor.actor_id,
            requested_by_actor_type=req_actor_type,
            requested_by_component_id=comp_id,
        ),
        request_id=req_id,
    )
    resp = PolicyDecisionResponse.from_decision(decision)
    if decision.identity_hiding_required or actor.is_confidential_masked:
        return resp.model_copy(
            update={"requested_by_actor_id": mask_identifier(resp.requested_by_actor_id)}
        )
    return resp


@router.get("/decisions/{decision_id}", response_model=PolicyDecisionResponse)
async def get_policy_decision(
    decision_id: UUID,
    actor: Annotated[
        ActorContext,
        Depends(require_roles(Role.OFFICER, Role.SUPERVISOR, Role.ADMIN)),
    ],
    policy_service: Annotated[PolicyService, Depends(get_policy_service)],
) -> PolicyDecisionResponse:
    """Retrieve a historical immutable policy decision without exposing protected identity."""
    decision = await policy_service.get_decision(decision_id)
    resp = PolicyDecisionResponse.from_decision(decision)
    if decision.identity_hiding_required or actor.is_confidential_masked:
        return resp.model_copy(
            update={"requested_by_actor_id": mask_identifier(resp.requested_by_actor_id)}
        )
    return resp


@router.get("/versions", response_model=PolicyVersionListResponse)
async def list_policy_versions(
    actor: Annotated[
        ActorContext,
        Depends(require_roles(Role.OFFICER, Role.SUPERVISOR, Role.ADMIN)),
    ],
    policy_service: Annotated[PolicyService, Depends(get_policy_service)],
    limit: Annotated[int, Query(ge=1, le=200)] = 50,
    offset: Annotated[int, Query(ge=0)] = 0,
) -> PolicyVersionListResponse:
    """List policy configuration versions ordered newest first."""
    _ = actor
    rows, has_more = await policy_service.list_versions(limit=limit, offset=offset)
    return PolicyVersionListResponse(
        items=[PolicyVersionResponse.from_record(item) for item in rows],
        limit=limit,
        offset=offset,
        has_more=has_more,
    )


@router.post(
    "/versions",
    response_model=PolicyVersionResponse,
    status_code=status.HTTP_201_CREATED,
)
async def create_policy_version(
    payload: PolicyVersionCreateRequest,
    request: Request,
    actor: Annotated[ActorContext, Depends(require_roles(Role.ADMIN))],
    policy_service: Annotated[PolicyService, Depends(get_policy_service)],
) -> PolicyVersionResponse:
    """Register a new traceable policy configuration version (Admin only)."""
    req_id = getattr(request.state, "request_id", None) or request_id_var.get()
    record = await policy_service.create_version(
        version=payload.version,
        confidence_threshold=payload.confidence_threshold,
        default_human_review=payload.default_human_review,
        activate=payload.activate,
        created_by=actor.actor_id,
        request_id=req_id,
    )
    return PolicyVersionResponse.from_record(record)
