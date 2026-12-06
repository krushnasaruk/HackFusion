"""Channel-agnostic complaint HTTP endpoints with fail-closed RBAC scoping."""

from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, Body, Depends, Query, Request, status

from app.api.dependencies import (
    get_complaint_service,
    get_complaint_workflow_service,
    get_duplicate_detection_service,
    get_sla_prediction_service,
    require_roles,
)
from app.core.errors import AuthorizationError
from app.core.logging import request_id_var
from app.core.security import ActorContext
from app.historical.services.duplicate_detection_service import DuplicateDetectionService
from app.models.enums import Channel, Role
from app.prediction.services.sla_prediction_service import SLAPredictionService
from app.schemas.complaint import (
    ComplaintCreateRequest,
    ComplaintListResponse,
    ComplaintResponse,
    ComplaintStatusSummary,
)
from app.schemas.historical import DuplicateCheckRequest, DuplicateCheckResponse
from app.schemas.prediction import SLAPredictionResponse
from app.services.complaint_service import ComplaintService
from app.services.complaint_workflow_service import ComplaintWorkflowService

router = APIRouter(prefix="/complaints", tags=["complaints"])


@router.post("", response_model=ComplaintResponse, status_code=status.HTTP_201_CREATED)
async def create_complaint(
    payload: ComplaintCreateRequest,
    request: Request,
    actor: Annotated[
        ActorContext,
        Depends(require_roles(Role.STUDENT, Role.OFFICER, Role.SUPERVISOR, Role.ADMIN)),
    ],
    complaint_service: Annotated[ComplaintService, Depends(get_complaint_service)],
) -> ComplaintResponse:
    """Create a confirmed grievance through the shared backend complaint service."""
    if actor.role == Role.STUDENT:
        expected_ref = (actor.channel_user_ref or actor.actor_id).strip()
        if payload.channel_user_ref.strip() != expected_ref:
            raise AuthorizationError("Students cannot submit complaints for another identity.")
        if actor.channel and payload.originating_channel.value != actor.channel.strip().lower():
            raise AuthorizationError("Students cannot submit complaints across channels.")

    req_id = getattr(request.state, "request_id", None) or request_id_var.get()
    record = await complaint_service.create_complaint(payload, request_id=req_id)
    return ComplaintResponse.from_record(record)


@router.get("", response_model=ComplaintListResponse)
async def list_my_complaints(
    actor: Annotated[
        ActorContext,
        Depends(require_roles(Role.STUDENT, Role.OFFICER, Role.SUPERVISOR, Role.ADMIN)),
    ],
    complaint_service: Annotated[ComplaintService, Depends(get_complaint_service)],
    workflow_service: Annotated[ComplaintWorkflowService, Depends(get_complaint_workflow_service)],
    originating_channel: Annotated[Channel, Query()] = Channel.WEB,
    channel_user_ref: Annotated[str | None, Query()] = None,
) -> ComplaintListResponse:
    """List grievance status summaries scoped to caller identity and department privilege."""
    if actor.role == Role.STUDENT:
        if actor.channel and originating_channel.value != actor.channel.strip().lower():
            raise AuthorizationError("Students cannot list complaints across channels.")
        expected_ref = (actor.channel_user_ref or actor.actor_id).strip()
        if channel_user_ref is not None and channel_user_ref.strip() != expected_ref:
            raise AuthorizationError("Students cannot inspect another user's complaints.")
        target_ref = expected_ref
    else:
        target_ref = (
            channel_user_ref.strip()
            if channel_user_ref is not None and channel_user_ref.strip()
            else actor.actor_id
        )

    records = await complaint_service.list_for_channel_user(
        originating_channel=originating_channel,
        channel_user_ref=target_ref,
    )
    if actor.role == Role.STUDENT and actor.scoped_complaint_id:
        records = [r for r in records if r.complaint_id == actor.scoped_complaint_id]
    elif actor.role in {Role.OFFICER, Role.SUPERVISOR} and actor.department_code:
        scoped_items = []
        for rec in records:
            try:
                await workflow_service.enforce_complaint_department_scope(actor, rec.complaint_id)
                scoped_items.append(rec)
            except AuthorizationError:
                continue
        records = scoped_items
    return ComplaintListResponse(
        items=[ComplaintStatusSummary.from_record(item) for item in records]
    )


@router.get("/{complaint_id}", response_model=ComplaintStatusSummary)
async def get_complaint_status(
    complaint_id: str,
    actor: Annotated[
        ActorContext,
        Depends(require_roles(Role.STUDENT, Role.OFFICER, Role.SUPERVISOR, Role.ADMIN)),
    ],
    complaint_service: Annotated[ComplaintService, Depends(get_complaint_service)],
    workflow_service: Annotated[ComplaintWorkflowService, Depends(get_complaint_workflow_service)],
    originating_channel: Annotated[Channel, Query()] = Channel.WEB,
    channel_user_ref: Annotated[str | None, Query()] = None,
) -> ComplaintStatusSummary:
    """Fetch complaint status enforcing strict ownership and department scope."""
    if actor.role == Role.STUDENT:
        if actor.channel and originating_channel.value != actor.channel.strip().lower():
            raise AuthorizationError("Students cannot inspect complaints across channels.")
        expected_ref = (actor.channel_user_ref or actor.actor_id).strip()
        if channel_user_ref is not None and channel_user_ref.strip() != expected_ref:
            raise AuthorizationError("Students cannot inspect another user's complaint status.")
        if actor.scoped_complaint_id and complaint_id.strip().upper() != actor.scoped_complaint_id:
            raise AuthorizationError("Session token is not authorized for this complaint.")
        target_ref = expected_ref
    else:
        await workflow_service.enforce_complaint_department_scope(actor, complaint_id)
        target_ref = (
            channel_user_ref.strip()
            if channel_user_ref is not None and channel_user_ref.strip()
            else actor.actor_id
        )

    record = await complaint_service.get_status_for_channel_user(
        complaint_id=complaint_id,
        originating_channel=originating_channel,
        channel_user_ref=target_ref,
    )
    return ComplaintStatusSummary.from_record(record)


@router.post("/{complaint_id}/duplicate-check", response_model=DuplicateCheckResponse)
async def check_complaint_duplicates(
    complaint_id: str,
    request: Request,
    actor: Annotated[
        ActorContext,
        Depends(require_roles(Role.OFFICER, Role.SUPERVISOR, Role.ADMIN)),
    ],
    duplicate_service: Annotated[
        DuplicateDetectionService, Depends(get_duplicate_detection_service)
    ],
    workflow_service: Annotated[ComplaintWorkflowService, Depends(get_complaint_workflow_service)],
    payload: Annotated[DuplicateCheckRequest | None, Body()] = None,
) -> DuplicateCheckResponse:
    """Evaluate candidate duplicate/related complaints using multi-signal scoring (staff only)."""
    await workflow_service.enforce_complaint_department_scope(actor, complaint_id)
    req_id = getattr(request.state, "request_id", None) or request_id_var.get()
    req_body = payload or DuplicateCheckRequest()
    return await duplicate_service.evaluate_complaint_duplicates(
        complaint_id,
        actor_id=actor.actor_id,
        jurisdiction=req_body.jurisdiction,
        locality=req_body.locality,
        top_k=req_body.top_k,
        request_id=req_id,
    )


@router.get("/{complaint_id}/related", response_model=DuplicateCheckResponse)
async def get_related_complaints(
    complaint_id: str,
    actor: Annotated[
        ActorContext,
        Depends(require_roles(Role.OFFICER, Role.SUPERVISOR, Role.ADMIN)),
    ],
    duplicate_service: Annotated[
        DuplicateDetectionService, Depends(get_duplicate_detection_service)
    ],
    workflow_service: Annotated[ComplaintWorkflowService, Depends(get_complaint_workflow_service)],
) -> DuplicateCheckResponse:
    """Retrieve persisted duplicate and related incident candidates (staff only)."""
    await workflow_service.enforce_complaint_department_scope(actor, complaint_id)
    return await duplicate_service.get_related_candidates(complaint_id)


@router.get("/{complaint_id}/prediction", response_model=SLAPredictionResponse)
async def get_complaint_sla_prediction(
    complaint_id: str,
    request: Request,
    actor: Annotated[
        ActorContext,
        Depends(require_roles(Role.OFFICER, Role.SUPERVISOR, Role.ADMIN)),
    ],
    sla_service: Annotated[SLAPredictionService, Depends(get_sla_prediction_service)],
    workflow_service: Annotated[ComplaintWorkflowService, Depends(get_complaint_workflow_service)],
    department_code: Annotated[str | None, Query(max_length=64)] = None,
    jurisdiction: Annotated[str | None, Query(max_length=128)] = None,
    taluka: Annotated[str | None, Query(max_length=128)] = None,
    persist: Annotated[bool, Query()] = True,
) -> SLAPredictionResponse:
    """Estimate SLA resolution duration and breach risk for one complaint (staff only)."""
    await workflow_service.enforce_complaint_department_scope(actor, complaint_id)
    req_id = getattr(request.state, "request_id", None) or request_id_var.get()
    pred = await sla_service.predict_for_complaint(
        complaint_id,
        actor_id=actor.actor_id,
        department_code=department_code,
        jurisdiction=jurisdiction,
        taluka=taluka,
        persist=persist,
        request_id=req_id,
    )
    return SLAPredictionResponse.from_record(pred)
