"""Authorized operational incident grouping endpoints preserving complaint identities."""

from __future__ import annotations

from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, Query, Request, status

from app.api.dependencies import (
    get_complaint_workflow_service,
    get_incident_service,
    get_realtime_broker,
    get_recurrence_prediction_service,
    require_roles,
)
from app.core.errors import AuthorizationError
from app.core.logging import request_id_var
from app.core.security import ActorContext
from app.historical.services.incident_service import IncidentService
from app.models.enums import Role
from app.models.historical import IncidentStatus
from app.prediction.services.recurrence_prediction_service import RecurrencePredictionService
from app.realtime.broker import RealtimeEventBroker
from app.schemas.historical import (
    IncidentComplaintItem,
    IncidentComplaintListResponse,
    IncidentCreateRequest,
    IncidentLinkComplaintRequest,
    IncidentListResponse,
    IncidentResponse,
)
from app.schemas.prediction import IncidentRiskResponse
from app.services.complaint_workflow_service import ComplaintWorkflowService

router = APIRouter(prefix="/incidents", tags=["incidents"])


async def _enforce_incident_department_scope(
    *,
    actor: ActorContext,
    incident_id: UUID,
    incident_service: IncidentService,
    workflow_service: ComplaintWorkflowService,
) -> None:
    if actor.role not in {Role.OFFICER, Role.SUPERVISOR} or not actor.department_code:
        return
    members = await incident_service.list_incident_complaints(incident_id)
    if not members.items:
        raise AuthorizationError("Incident contains no complaints inside your department scope.")
    for item in members.items:
        await workflow_service.enforce_complaint_department_scope(actor, item.complaint_id)


@router.get("", response_model=IncidentListResponse)
async def list_incidents(
    actor: Annotated[
        ActorContext,
        Depends(require_roles(Role.OFFICER, Role.SUPERVISOR, Role.ADMIN)),
    ],
    incident_service: Annotated[IncidentService, Depends(get_incident_service)],
    workflow_service: Annotated[ComplaintWorkflowService, Depends(get_complaint_workflow_service)],
    incident_status: Annotated[IncidentStatus | None, Query(alias="status")] = None,
    category_code: Annotated[str | None, Query(max_length=64)] = None,
    jurisdiction: Annotated[str | None, Query(max_length=128)] = None,
    limit: Annotated[int, Query(ge=1, le=200)] = 50,
    offset: Annotated[int, Query(ge=0)] = 0,
) -> IncidentListResponse:
    """List incident groups scoped to caller department privilege."""
    res = await incident_service.list_incidents(
        status=incident_status,
        category_code=category_code,
        jurisdiction=jurisdiction,
        limit=limit,
        offset=offset,
    )
    if actor.role not in {Role.OFFICER, Role.SUPERVISOR} or not actor.department_code:
        return res
    scoped_items: list[IncidentResponse] = []
    for inc in res.items:
        try:
            await _enforce_incident_department_scope(
                actor=actor,
                incident_id=inc.incident_id,
                incident_service=incident_service,
                workflow_service=workflow_service,
            )
            scoped_items.append(inc)
        except AuthorizationError:
            continue
    return IncidentListResponse(
        items=scoped_items,
        limit=res.limit,
        offset=res.offset,
        has_more=res.has_more,
    )


@router.post("", response_model=IncidentResponse, status_code=status.HTTP_201_CREATED)
async def create_incident(
    payload: IncidentCreateRequest,
    request: Request,
    actor: Annotated[
        ActorContext,
        Depends(require_roles(Role.OFFICER, Role.SUPERVISOR, Role.ADMIN)),
    ],
    incident_service: Annotated[IncidentService, Depends(get_incident_service)],
    workflow_service: Annotated[ComplaintWorkflowService, Depends(get_complaint_workflow_service)],
    realtime_broker: Annotated[RealtimeEventBroker, Depends(get_realtime_broker)],
) -> IncidentResponse:
    """Create a new operational incident without modifying or deleting individual complaints."""
    dept_code: str | None = None
    if (
        actor.role in {Role.OFFICER, Role.SUPERVISOR}
        and actor.department_code
        and not payload.initial_complaint_id
    ):
        raise AuthorizationError(
            "Department-scoped staff must provide initial_complaint_id within their department "
            "when creating an incident."
        )
    if payload.initial_complaint_id:
        comp = await workflow_service.enforce_complaint_department_scope(
            actor, payload.initial_complaint_id
        )
        dept_code = comp.assigned_department_code
    req_id = getattr(request.state, "request_id", None) or request_id_var.get()
    res = await incident_service.create_incident(
        payload,
        actor_id=actor.actor_id,
        request_id=req_id,
    )
    await realtime_broker.publish(
        event_type="incident.updated",
        incident_id=str(res.incident_id),
        department_code=dept_code or actor.department_code,
        target_roles=(Role.OFFICER, Role.SUPERVISOR, Role.ADMIN),
        payload={"incident_id": str(res.incident_id), "complaint_count": res.complaint_count},
    )
    return res


@router.get("/{incident_id}", response_model=IncidentResponse)
async def get_incident(
    incident_id: UUID,
    actor: Annotated[
        ActorContext,
        Depends(require_roles(Role.OFFICER, Role.SUPERVISOR, Role.ADMIN)),
    ],
    incident_service: Annotated[IncidentService, Depends(get_incident_service)],
    workflow_service: Annotated[ComplaintWorkflowService, Depends(get_complaint_workflow_service)],
) -> IncidentResponse:
    """Fetch summary details for a single incident group within caller scope."""
    await _enforce_incident_department_scope(
        actor=actor,
        incident_id=incident_id,
        incident_service=incident_service,
        workflow_service=workflow_service,
    )
    return await incident_service.get_incident(incident_id)


@router.get("/{incident_id}/complaints", response_model=IncidentComplaintListResponse)
async def list_incident_complaints(
    incident_id: UUID,
    actor: Annotated[
        ActorContext,
        Depends(require_roles(Role.OFFICER, Role.SUPERVISOR, Role.ADMIN)),
    ],
    incident_service: Annotated[IncidentService, Depends(get_incident_service)],
    workflow_service: Annotated[ComplaintWorkflowService, Depends(get_complaint_workflow_service)],
) -> IncidentComplaintListResponse:
    """List all individual citizen complaints grouped under an incident (masked identities)."""
    await _enforce_incident_department_scope(
        actor=actor,
        incident_id=incident_id,
        incident_service=incident_service,
        workflow_service=workflow_service,
    )
    return await incident_service.list_incident_complaints(incident_id)


@router.post(
    "/{incident_id}/complaints",
    response_model=IncidentComplaintItem,
    status_code=status.HTTP_201_CREATED,
)
async def link_complaint_to_incident(
    incident_id: UUID,
    payload: IncidentLinkComplaintRequest,
    request: Request,
    actor: Annotated[
        ActorContext,
        Depends(require_roles(Role.OFFICER, Role.SUPERVISOR, Role.ADMIN)),
    ],
    incident_service: Annotated[IncidentService, Depends(get_incident_service)],
    workflow_service: Annotated[ComplaintWorkflowService, Depends(get_complaint_workflow_service)],
    realtime_broker: Annotated[RealtimeEventBroker, Depends(get_realtime_broker)],
) -> IncidentComplaintItem:
    """Explicitly link an existing complaint to an incident with full audit trail."""
    await _enforce_incident_department_scope(
        actor=actor,
        incident_id=incident_id,
        incident_service=incident_service,
        workflow_service=workflow_service,
    )
    comp = await workflow_service.enforce_complaint_department_scope(actor, payload.complaint_id)
    req_id = getattr(request.state, "request_id", None) or request_id_var.get()
    item = await incident_service.link_complaint(
        incident_id=incident_id,
        payload=payload,
        actor_id=actor.actor_id,
        request_id=req_id,
    )
    await realtime_broker.publish(
        event_type="incident.updated",
        complaint_id=item.complaint_id,
        department_code=comp.assigned_department_code or actor.department_code,
        incident_id=str(incident_id),
        target_roles=(Role.OFFICER, Role.SUPERVISOR, Role.ADMIN),
        payload={"incident_id": str(incident_id), "complaint_id": item.complaint_id},
    )
    return item


@router.delete("/{incident_id}/complaints/{complaint_id}", status_code=status.HTTP_204_NO_CONTENT)
async def unlink_complaint_from_incident(
    incident_id: UUID,
    complaint_id: str,
    request: Request,
    actor: Annotated[
        ActorContext,
        Depends(require_roles(Role.OFFICER, Role.SUPERVISOR, Role.ADMIN)),
    ],
    incident_service: Annotated[IncidentService, Depends(get_incident_service)],
    workflow_service: Annotated[ComplaintWorkflowService, Depends(get_complaint_workflow_service)],
    realtime_broker: Annotated[RealtimeEventBroker, Depends(get_realtime_broker)],
    reason: Annotated[
        str, Query(min_length=5, max_length=300)
    ] = "Officer unlinked complaint after review.",
) -> None:
    """Unlink a complaint from an incident while preserving the original complaint record."""
    await _enforce_incident_department_scope(
        actor=actor,
        incident_id=incident_id,
        incident_service=incident_service,
        workflow_service=workflow_service,
    )
    comp = await workflow_service.enforce_complaint_department_scope(actor, complaint_id)
    req_id = getattr(request.state, "request_id", None) or request_id_var.get()
    await incident_service.unlink_complaint(
        incident_id=incident_id,
        complaint_id=complaint_id,
        actor_id=actor.actor_id,
        reason=reason,
        request_id=req_id,
    )
    await realtime_broker.publish(
        event_type="incident.updated",
        complaint_id=complaint_id.strip().upper(),
        department_code=comp.assigned_department_code or actor.department_code,
        incident_id=str(incident_id),
        target_roles=(Role.OFFICER, Role.SUPERVISOR, Role.ADMIN),
        payload={"incident_id": str(incident_id), "complaint_id": complaint_id.strip().upper()},
    )


@router.get("/{incident_id}/risk", response_model=IncidentRiskResponse)
async def get_incident_risk(
    incident_id: UUID,
    actor: Annotated[
        ActorContext,
        Depends(require_roles(Role.OFFICER, Role.SUPERVISOR, Role.ADMIN)),
    ],
    incident_service: Annotated[IncidentService, Depends(get_incident_service)],
    workflow_service: Annotated[ComplaintWorkflowService, Depends(get_complaint_workflow_service)],
    recurrence_service: Annotated[
        RecurrencePredictionService, Depends(get_recurrence_prediction_service)
    ],
) -> IncidentRiskResponse:
    """Evaluate incident recurrence risk, volume spike indicators, and SLA breaches."""
    await _enforce_incident_department_scope(
        actor=actor,
        incident_id=incident_id,
        incident_service=incident_service,
        workflow_service=workflow_service,
    )
    assessment = await recurrence_service.evaluate_incident_risk(incident_id)
    return IncidentRiskResponse.from_assessment(assessment)
