"""Authorized officer dashboard & citizen grievance tracking/dispute endpoints."""

from __future__ import annotations

from datetime import datetime
from typing import Annotated

from fastapi import APIRouter, Depends, Query, Request, status

from app.api.dependencies import (
    get_assignment_service,
    get_clock,
    get_complaint_workflow_service,
    require_roles,
)
from app.core.logging import request_id_var
from app.core.security import ActorContext
from app.interfaces.clock import Clock
from app.models.assignment import DepartmentOfficerRecord
from app.models.enums import Channel, ComplaintStatus, Role, RoutingStatus
from app.schemas.phase8 import (
    AssignComplaintRequest,
    ChangeComplaintStatusRequest,
    CitizenClarificationSubmitRequest,
    CitizenComplaintDetailResponse,
    CitizenComplaintListResponse,
    CitizenComplaintSummaryItem,
    CitizenDisputeResolutionRequest,
    ComplaintAssignmentHistoryResponse,
    ComplaintAssignmentResponse,
    ComplaintCommunicationResponse,
    DepartmentOfficerResponse,
    DepartmentOfficerUpsertRequest,
    DepartmentWorkloadResponse,
    EscalateComplaintRequest,
    InternalNoteRequest,
    OfficerCsvImportRequest,
    OfficerDashboardSummaryResponse,
    OfficerImportSummaryResponse,
    OfficerListResponse,
    OfficerWorkloadResponse,
    ProposeResolutionRequest,
    ReclassifyComplaintRequest,
    RequestClarificationRequest,
    StaffAssignmentMutationResponse,
    StaffComplaintDetailResponse,
    StaffComplaintListItemResponse,
    StaffComplaintListResponse,
    UnassignOfficerRequest,
    WorkloadsDashboardResponse,
)
from app.services.assignment_service import AssignmentEngineService
from app.services.complaint_workflow_service import ComplaintWorkflowService

staff_router = APIRouter(tags=["officer-dashboard"])
citizen_router = APIRouter(prefix="/citizen", tags=["citizen-tracking"])


@staff_router.get("/staff/dashboard/summary", response_model=OfficerDashboardSummaryResponse)
async def get_officer_dashboard_summary(
    actor: Annotated[
        ActorContext,
        Depends(require_roles(Role.OFFICER, Role.SUPERVISOR, Role.ADMIN)),
    ],
    workflow_service: Annotated[ComplaintWorkflowService, Depends(get_complaint_workflow_service)],
) -> OfficerDashboardSummaryResponse:
    """Return live operational KPI summary counts scoped to caller privileges."""
    summary = await workflow_service.get_dashboard_summary(actor)
    return OfficerDashboardSummaryResponse.from_summary(summary)


@staff_router.get("/staff/complaints", response_model=StaffComplaintListResponse)
async def list_staff_complaints(
    actor: Annotated[
        ActorContext,
        Depends(require_roles(Role.OFFICER, Role.SUPERVISOR, Role.ADMIN)),
    ],
    workflow_service: Annotated[ComplaintWorkflowService, Depends(get_complaint_workflow_service)],
    search: Annotated[str | None, Query(max_length=120)] = None,
    category_code: Annotated[str | None, Query(max_length=64)] = None,
    department_code: Annotated[str | None, Query(max_length=64)] = None,
    assigned_officer_id: Annotated[str | None, Query(max_length=128)] = None,
    routing_status: Annotated[RoutingStatus | None, Query()] = None,
    complaint_status: Annotated[ComplaintStatus | None, Query(alias="status")] = None,
    urgency: Annotated[str | None, Query(max_length=16)] = None,
    originating_channel: Annotated[Channel | None, Query()] = None,
    sla_state: Annotated[str | None, Query(max_length=32)] = None,
    requires_human_review: Annotated[bool | None, Query()] = None,
    incident_linked: Annotated[bool | None, Query()] = None,
    date_from: Annotated[datetime | None, Query()] = None,
    date_to: Annotated[datetime | None, Query()] = None,
    limit: Annotated[int, Query(ge=1, le=200)] = 50,
    offset: Annotated[int, Query(ge=0)] = 0,
) -> StaffComplaintListResponse:
    """Search and filter grievance queue for officers, supervisors, and admins."""
    items = await workflow_service.list_staff_complaints(
        actor,
        search=search,
        category_code=category_code,
        department_code=department_code,
        assigned_officer_id=assigned_officer_id,
        routing_status=routing_status,
        status=complaint_status,
        urgency=urgency,
        originating_channel=originating_channel,
        sla_state=sla_state,
        requires_human_review=requires_human_review,
        incident_linked=incident_linked,
        created_after=date_from,
        created_before=date_to,
        limit=limit,
        offset=offset,
    )
    return StaffComplaintListResponse(
        items=[StaffComplaintListItemResponse.from_item(i) for i in items],
        limit=limit,
        offset=offset,
    )


@staff_router.get("/staff/complaints/{complaint_id}", response_model=StaffComplaintDetailResponse)
async def get_staff_complaint_detail(
    complaint_id: str,
    actor: Annotated[
        ActorContext,
        Depends(require_roles(Role.OFFICER, Role.SUPERVISOR, Role.ADMIN)),
    ],
    workflow_service: Annotated[ComplaintWorkflowService, Depends(get_complaint_workflow_service)],
    include_rag: Annotated[bool, Query()] = True,
) -> StaffComplaintDetailResponse:
    """Retrieve complete operational workspace view for an authorized staff member."""
    detail = await workflow_service.get_staff_complaint_detail(
        actor,
        complaint_id,
        include_rag=include_rag,
    )
    return StaffComplaintDetailResponse.from_detail(detail)


@staff_router.post(
    "/complaints/{complaint_id}/assign",
    response_model=StaffAssignmentMutationResponse,
)
async def assign_complaint(
    complaint_id: str,
    payload: AssignComplaintRequest,
    request: Request,
    actor: Annotated[
        ActorContext,
        Depends(require_roles(Role.OFFICER, Role.SUPERVISOR, Role.ADMIN)),
    ],
    workflow_service: Annotated[ComplaintWorkflowService, Depends(get_complaint_workflow_service)],
) -> StaffAssignmentMutationResponse:
    """Assign complaint to a department and/or officer cleanly with audit and notification."""
    req_id = getattr(request.state, "request_id", None) or request_id_var.get()
    updated = await workflow_service.assign_complaint(
        actor,
        complaint_id=complaint_id,
        department_code=payload.department_code,
        officer_id=payload.officer_id,
        reason=payload.reason,
        internal_remark=payload.internal_remark,
        expected_version=payload.expected_version,
        request_id=req_id,
    )
    return StaffAssignmentMutationResponse.from_record(updated)


@staff_router.post(
    "/complaints/{complaint_id}/unassign-officer",
    response_model=StaffAssignmentMutationResponse,
)
async def unassign_complaint_officer(
    complaint_id: str,
    payload: UnassignOfficerRequest,
    request: Request,
    actor: Annotated[
        ActorContext,
        Depends(require_roles(Role.SUPERVISOR, Role.ADMIN)),
    ],
    assignment_service: Annotated[AssignmentEngineService, Depends(get_assignment_service)],
) -> StaffAssignmentMutationResponse:
    """Clear officer assignment cleanly while preserving department queue ownership."""
    req_id = getattr(request.state, "request_id", None) or request_id_var.get()
    updated = await assignment_service.unassign_officer(
        actor,
        complaint_id=complaint_id,
        reason=payload.reason,
        internal_remark=payload.internal_remark,
        expected_version=payload.expected_version,
        request_id=req_id,
    )
    return StaffAssignmentMutationResponse.from_record(updated)


@staff_router.post(
    "/complaints/{complaint_id}/reclassify",
    response_model=StaffAssignmentMutationResponse,
)
async def reclassify_complaint_category(
    complaint_id: str,
    payload: ReclassifyComplaintRequest,
    request: Request,
    actor: Annotated[
        ActorContext,
        Depends(require_roles(Role.SUPERVISOR, Role.ADMIN)),
    ],
    assignment_service: Annotated[AssignmentEngineService, Depends(get_assignment_service)],
) -> StaffAssignmentMutationResponse:
    """Reclassify complaint category and re-evaluate deterministic policy + routing."""
    req_id = getattr(request.state, "request_id", None) or request_id_var.get()
    updated = await assignment_service.reclassify_category(
        actor,
        complaint_id=complaint_id,
        new_category_code=payload.category_code,
        new_subcategory_code=payload.subcategory_code,
        reason=payload.reason,
        internal_remark=payload.internal_remark,
        expected_version=payload.expected_version,
        request_id=req_id,
    )
    return StaffAssignmentMutationResponse.from_record(updated)


@staff_router.get(
    "/complaints/{complaint_id}/assignments",
    response_model=ComplaintAssignmentHistoryResponse,
)
async def get_complaint_assignment_history(
    complaint_id: str,
    actor: Annotated[
        ActorContext,
        Depends(require_roles(Role.OFFICER, Role.SUPERVISOR, Role.ADMIN)),
    ],
    assignment_service: Annotated[AssignmentEngineService, Depends(get_assignment_service)],
) -> ComplaintAssignmentHistoryResponse:
    """Retrieve immutable assignment and routing history for one scoped complaint."""
    entries = await assignment_service.list_assignment_history(actor, complaint_id=complaint_id)
    return ComplaintAssignmentHistoryResponse(
        complaint_id=complaint_id.strip().upper(),
        items=[ComplaintAssignmentResponse.from_record(e) for e in entries],
    )


@staff_router.get("/staff/officers", response_model=OfficerListResponse)
async def list_staff_officers(
    actor: Annotated[
        ActorContext,
        Depends(require_roles(Role.OFFICER, Role.SUPERVISOR, Role.ADMIN)),
    ],
    assignment_service: Annotated[AssignmentEngineService, Depends(get_assignment_service)],
    department_code: Annotated[str | None, Query(max_length=64)] = None,
    include_inactive: Annotated[bool, Query()] = False,
) -> OfficerListResponse:
    """List authorized department officer directory entries scoped to caller privileges."""
    officers = await assignment_service.list_officers_for_staff(
        actor,
        department_code=department_code,
        include_inactive=include_inactive,
    )
    return OfficerListResponse(
        items=[DepartmentOfficerResponse.from_record(o) for o in officers],
        total=len(officers),
    )


@staff_router.get("/staff/workloads", response_model=WorkloadsDashboardResponse)
async def get_staff_workloads(
    actor: Annotated[
        ActorContext,
        Depends(require_roles(Role.OFFICER, Role.SUPERVISOR, Role.ADMIN)),
    ],
    assignment_service: Annotated[AssignmentEngineService, Depends(get_assignment_service)],
    department_code: Annotated[str | None, Query(max_length=64)] = None,
    include_inactive: Annotated[bool, Query()] = False,
) -> WorkloadsDashboardResponse:
    """Return live RBAC-scoped officer and department workload & capacity telemetry."""
    officers, departments = await assignment_service.get_workloads_for_staff(
        actor,
        department_code=department_code,
        include_inactive=include_inactive,
    )
    return WorkloadsDashboardResponse(
        officers=[OfficerWorkloadResponse.from_summary(o) for o in officers],
        departments=[DepartmentWorkloadResponse.from_summary(d) for d in departments],
    )


@staff_router.post(
    "/admin/officers",
    response_model=DepartmentOfficerResponse,
    status_code=status.HTTP_200_OK,
)
async def upsert_admin_officer(
    payload: DepartmentOfficerUpsertRequest,
    request: Request,
    actor: Annotated[
        ActorContext,
        Depends(require_roles(Role.ADMIN)),
    ],
    assignment_service: Annotated[AssignmentEngineService, Depends(get_assignment_service)],
    clock: Annotated[Clock, Depends(get_clock)],
) -> DepartmentOfficerResponse:
    """Create or update a department officer directory record (admin only)."""
    now = clock.now_utc()
    req_id = getattr(request.state, "request_id", None) or request_id_var.get()
    stored = await assignment_service.upsert_officer(
        actor,
        officer=DepartmentOfficerRecord(
            officer_id=payload.officer_id,
            display_name=payload.display_name,
            department_code=payload.department_code,
            jurisdiction=payload.jurisdiction,
            taluka=payload.taluka,
            category_specializations=tuple(payload.category_specializations),
            is_supervisor=payload.is_supervisor,
            is_active=payload.is_active,
            is_available=payload.is_available,
            max_active_workload=payload.max_active_workload,
            source_version=payload.source_version,
            created_at=now,
            updated_at=now,
        ),
        request_id=req_id,
    )
    return DepartmentOfficerResponse.from_record(stored)


@staff_router.post(
    "/admin/officers/import-csv",
    response_model=OfficerImportSummaryResponse,
    status_code=status.HTTP_200_OK,
)
async def import_admin_officers_csv(
    payload: OfficerCsvImportRequest,
    request: Request,
    actor: Annotated[
        ActorContext,
        Depends(require_roles(Role.ADMIN)),
    ],
    assignment_service: Annotated[AssignmentEngineService, Depends(get_assignment_service)],
) -> OfficerImportSummaryResponse:
    """Idempotently import department officers from validated CSV (admin only)."""
    req_id = getattr(request.state, "request_id", None) or request_id_var.get()
    summary = await assignment_service.import_officers_csv(
        actor,
        csv_text=payload.csv_text,
        request_id=req_id,
    )
    return OfficerImportSummaryResponse(
        officers_upserted=summary.officers_upserted,
        source_version=summary.source_version,
        officer_ids=list(summary.officer_ids),
    )


@staff_router.post(
    "/complaints/{complaint_id}/status",
    response_model=CitizenComplaintSummaryItem,
)
async def change_complaint_status(
    complaint_id: str,
    payload: ChangeComplaintStatusRequest,
    request: Request,
    actor: Annotated[
        ActorContext,
        Depends(require_roles(Role.OFFICER, Role.SUPERVISOR, Role.ADMIN)),
    ],
    workflow_service: Annotated[ComplaintWorkflowService, Depends(get_complaint_workflow_service)],
) -> CitizenComplaintSummaryItem:
    """Update complaint lifecycle status respecting sensitive human sign-off rules."""
    req_id = getattr(request.state, "request_id", None) or request_id_var.get()
    updated = await workflow_service.change_status(
        actor,
        complaint_id=complaint_id,
        new_status=payload.status,
        reason=payload.reason,
        request_id=req_id,
    )
    return CitizenComplaintSummaryItem.from_record(updated)


@staff_router.post(
    "/complaints/{complaint_id}/notes",
    response_model=ComplaintCommunicationResponse,
    status_code=status.HTTP_201_CREATED,
)
async def add_complaint_internal_note(
    complaint_id: str,
    payload: InternalNoteRequest,
    request: Request,
    actor: Annotated[
        ActorContext,
        Depends(require_roles(Role.OFFICER, Role.SUPERVISOR, Role.ADMIN)),
    ],
    workflow_service: Annotated[ComplaintWorkflowService, Depends(get_complaint_workflow_service)],
) -> ComplaintCommunicationResponse:
    """Record a confidential staff-only internal note."""
    req_id = getattr(request.state, "request_id", None) or request_id_var.get()
    saved = await workflow_service.add_internal_note(
        actor,
        complaint_id=complaint_id,
        body=payload.body,
        request_id=req_id,
    )
    return ComplaintCommunicationResponse.from_record(saved)


@staff_router.post(
    "/complaints/{complaint_id}/request-clarification",
    response_model=ComplaintCommunicationResponse,
    status_code=status.HTTP_201_CREATED,
)
async def request_complaint_clarification(
    complaint_id: str,
    payload: RequestClarificationRequest,
    request: Request,
    actor: Annotated[
        ActorContext,
        Depends(require_roles(Role.OFFICER, Role.SUPERVISOR, Role.ADMIN)),
    ],
    workflow_service: Annotated[ComplaintWorkflowService, Depends(get_complaint_workflow_service)],
) -> ComplaintCommunicationResponse:
    """Send a citizen-visible clarification request and update complaint status."""
    req_id = getattr(request.state, "request_id", None) or request_id_var.get()
    saved = await workflow_service.request_clarification(
        actor,
        complaint_id=complaint_id,
        question=payload.question,
        request_id=req_id,
    )
    return ComplaintCommunicationResponse.from_record(saved)


@staff_router.post(
    "/complaints/{complaint_id}/propose-resolution",
    response_model=CitizenComplaintSummaryItem,
)
async def propose_complaint_resolution(
    complaint_id: str,
    payload: ProposeResolutionRequest,
    request: Request,
    actor: Annotated[
        ActorContext,
        Depends(require_roles(Role.OFFICER, Role.SUPERVISOR, Role.ADMIN)),
    ],
    workflow_service: Annotated[ComplaintWorkflowService, Depends(get_complaint_workflow_service)],
) -> CitizenComplaintSummaryItem:
    """Propose a resolution awaiting citizen confirmation or dispute."""
    req_id = getattr(request.state, "request_id", None) or request_id_var.get()
    updated = await workflow_service.propose_resolution(
        actor,
        complaint_id=complaint_id,
        resolution_summary=payload.resolution_summary,
        request_id=req_id,
    )
    return CitizenComplaintSummaryItem.from_record(updated)


@staff_router.post(
    "/complaints/{complaint_id}/escalate",
    response_model=ComplaintCommunicationResponse,
    status_code=status.HTTP_201_CREATED,
)
async def escalate_complaint_to_supervisor(
    complaint_id: str,
    payload: EscalateComplaintRequest,
    request: Request,
    actor: Annotated[
        ActorContext,
        Depends(require_roles(Role.OFFICER, Role.SUPERVISOR, Role.ADMIN)),
    ],
    workflow_service: Annotated[ComplaintWorkflowService, Depends(get_complaint_workflow_service)],
) -> ComplaintCommunicationResponse:
    """Escalate grievance for supervisor attention with audit and alert."""
    req_id = getattr(request.state, "request_id", None) or request_id_var.get()
    saved = await workflow_service.escalate_complaint(
        actor,
        complaint_id=complaint_id,
        reason=payload.reason,
        request_id=req_id,
    )
    return ComplaintCommunicationResponse.from_record(saved)


@citizen_router.get("/complaints", response_model=CitizenComplaintListResponse)
async def list_citizen_complaints(
    actor: Annotated[
        ActorContext,
        Depends(require_roles(Role.STUDENT)),
    ],
    workflow_service: Annotated[ComplaintWorkflowService, Depends(get_complaint_workflow_service)],
    limit: Annotated[int, Query(ge=1, le=100)] = 50,
    offset: Annotated[int, Query(ge=0)] = 0,
) -> CitizenComplaintListResponse:
    """List authenticated citizen's own complaints across intake channels."""
    records = await workflow_service.list_citizen_complaints(actor, limit=limit, offset=offset)
    return CitizenComplaintListResponse(
        items=[CitizenComplaintSummaryItem.from_record(r) for r in records]
    )


@citizen_router.get("/complaints/{complaint_id}", response_model=CitizenComplaintDetailResponse)
async def get_citizen_complaint_detail(
    complaint_id: str,
    actor: Annotated[
        ActorContext,
        Depends(require_roles(Role.STUDENT)),
    ],
    workflow_service: Annotated[ComplaintWorkflowService, Depends(get_complaint_workflow_service)],
) -> CitizenComplaintDetailResponse:
    """Retrieve citizen-safe complaint status and permitted updates strictly owned by caller."""
    rec, updates = await workflow_service.get_citizen_complaint_detail(actor, complaint_id)
    return CitizenComplaintDetailResponse.from_pair(rec, updates)


@citizen_router.post(
    "/complaints/{complaint_id}/clarify",
    response_model=CitizenComplaintSummaryItem,
)
async def submit_citizen_clarification(
    complaint_id: str,
    payload: CitizenClarificationSubmitRequest,
    request: Request,
    actor: Annotated[
        ActorContext,
        Depends(require_roles(Role.STUDENT)),
    ],
    workflow_service: Annotated[ComplaintWorkflowService, Depends(get_complaint_workflow_service)],
) -> CitizenComplaintSummaryItem:
    """Respond to an active clarification request on an owned complaint."""
    req_id = getattr(request.state, "request_id", None) or request_id_var.get()
    updated = await workflow_service.submit_citizen_clarification(
        actor,
        complaint_id=complaint_id,
        response_text=payload.response_text,
        request_id=req_id,
    )
    return CitizenComplaintSummaryItem.from_record(updated)


@citizen_router.post(
    "/complaints/{complaint_id}/resolution/confirm",
    response_model=CitizenComplaintSummaryItem,
)
async def confirm_complaint_resolution(
    complaint_id: str,
    request: Request,
    actor: Annotated[
        ActorContext,
        Depends(require_roles(Role.STUDENT)),
    ],
    workflow_service: Annotated[ComplaintWorkflowService, Depends(get_complaint_workflow_service)],
) -> CitizenComplaintSummaryItem:
    """Citizen confirms proposed resolution (sensitive cases preserve supervisor sign-off)."""
    req_id = getattr(request.state, "request_id", None) or request_id_var.get()
    updated = await workflow_service.citizen_confirm_resolution(
        actor,
        complaint_id=complaint_id,
        request_id=req_id,
    )
    return CitizenComplaintSummaryItem.from_record(updated)


@citizen_router.post(
    "/complaints/{complaint_id}/resolution/dispute",
    response_model=CitizenComplaintSummaryItem,
)
async def dispute_complaint_resolution(
    complaint_id: str,
    payload: CitizenDisputeResolutionRequest,
    request: Request,
    actor: Annotated[
        ActorContext,
        Depends(require_roles(Role.STUDENT)),
    ],
    workflow_service: Annotated[ComplaintWorkflowService, Depends(get_complaint_workflow_service)],
) -> CitizenComplaintSummaryItem:
    """Citizen disputes resolution, atomically reopening grievance with audit & notice."""
    req_id = getattr(request.state, "request_id", None) or request_id_var.get()
    updated = await workflow_service.citizen_dispute_resolution(
        actor,
        complaint_id=complaint_id,
        reason=payload.reason,
        request_id=req_id,
    )
    return CitizenComplaintSummaryItem.from_record(updated)
