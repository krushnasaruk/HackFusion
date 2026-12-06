"""Phase 6 historical ingestion, RAG retrieval, and admin embedding endpoints."""

from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, Depends, Query, Request

from app.api.dependencies import (
    get_complaint_workflow_service,
    get_historical_import_service,
    get_historical_retrieval_service,
    require_roles,
)
from app.core.logging import request_id_var
from app.core.security import ActorContext, mask_identifier
from app.historical.services.import_service import HistoricalImportService
from app.historical.services.retrieval_service import HistoricalRetrievalService
from app.models.enums import Role
from app.models.historical import ResolutionStatus
from app.schemas.historical import (
    EmbeddingRebuildRequest,
    EmbeddingRebuildResponse,
    EmbeddingStatusResponse,
    HistoricalCaseListResponse,
    HistoricalCaseResponse,
    HistoricalCompareRequest,
    HistoricalCompareResponse,
    HistoricalEvidenceResponse,
    HistoricalImportListResponse,
    HistoricalImportRequest,
    HistoricalImportSummary,
    HistoricalSearchRequest,
)
from app.services.complaint_workflow_service import ComplaintWorkflowService

admin_historical_router = APIRouter(
    prefix="/admin/historical",
    tags=["historical-admin"],
)
admin_embeddings_router = APIRouter(
    prefix="/admin/embeddings",
    tags=["embeddings-admin"],
)
historical_router = APIRouter(
    prefix="/historical",
    tags=["historical-intelligence"],
)


@admin_historical_router.post("/validate", response_model=HistoricalImportSummary)
async def validate_historical_csv(
    payload: HistoricalImportRequest,
    request: Request,
    actor: Annotated[ActorContext, Depends(require_roles(Role.ADMIN))],
    import_service: Annotated[HistoricalImportService, Depends(get_historical_import_service)],
) -> HistoricalImportSummary:
    """Dry-run validate a historical grievance CSV without committing rows or vectors."""
    req_id = getattr(request.state, "request_id", None) or request_id_var.get()
    return await import_service.validate_or_import(
        payload,
        actor_id=actor.actor_id,
        dry_run=True,
        request_id=req_id,
    )


@admin_historical_router.post("/import", response_model=HistoricalImportSummary)
async def import_historical_csv(
    payload: HistoricalImportRequest,
    request: Request,
    actor: Annotated[ActorContext, Depends(require_roles(Role.ADMIN))],
    import_service: Annotated[HistoricalImportService, Depends(get_historical_import_service)],
) -> HistoricalImportSummary:
    """Transactionally validate and import historical grievances (admin-only)."""
    req_id = getattr(request.state, "request_id", None) or request_id_var.get()
    return await import_service.validate_or_import(
        payload,
        actor_id=actor.actor_id,
        dry_run=False,
        request_id=req_id,
    )


@admin_historical_router.get("/imports", response_model=HistoricalImportListResponse)
async def list_historical_imports(
    actor: Annotated[ActorContext, Depends(require_roles(Role.ADMIN))],
    import_service: Annotated[HistoricalImportService, Depends(get_historical_import_service)],
    limit: Annotated[int, Query(ge=1, le=200)] = 50,
    offset: Annotated[int, Query(ge=0)] = 0,
) -> HistoricalImportListResponse:
    """List paginated historical dataset import audit batches (admin-only)."""
    _ = actor
    return await import_service.list_imports(limit=limit, offset=offset)


@admin_embeddings_router.post("/rebuild", response_model=EmbeddingRebuildResponse)
async def rebuild_embeddings(
    payload: EmbeddingRebuildRequest,
    request: Request,
    actor: Annotated[ActorContext, Depends(require_roles(Role.ADMIN))],
    import_service: Annotated[HistoricalImportService, Depends(get_historical_import_service)],
) -> EmbeddingRebuildResponse:
    """Incrementally sync or rebuild pgvector embeddings (admin-only)."""
    req_id = getattr(request.state, "request_id", None) or request_id_var.get()
    return await import_service.rebuild_embeddings(
        payload,
        actor_id=actor.actor_id,
        request_id=req_id,
    )


@admin_embeddings_router.get("/status", response_model=EmbeddingStatusResponse)
async def get_embedding_status(
    actor: Annotated[ActorContext, Depends(require_roles(Role.ADMIN))],
    import_service: Annotated[HistoricalImportService, Depends(get_historical_import_service)],
) -> EmbeddingStatusResponse:
    """Return vector coverage and model parity summary (admin-only; never exposes raw vectors)."""
    _ = actor
    return await import_service.get_embedding_status()


@historical_router.get("/cases", response_model=HistoricalCaseListResponse)
async def list_historical_cases(
    actor: Annotated[
        ActorContext,
        Depends(require_roles(Role.OFFICER, Role.SUPERVISOR, Role.ADMIN)),
    ],
    import_service: Annotated[HistoricalImportService, Depends(get_historical_import_service)],
    category_code: Annotated[str | None, Query(max_length=64)] = None,
    jurisdiction: Annotated[str | None, Query(max_length=128)] = None,
    resolution_status: Annotated[ResolutionStatus | None, Query()] = None,
    limit: Annotated[int, Query(ge=1, le=200)] = 50,
    offset: Annotated[int, Query(ge=0)] = 0,
) -> HistoricalCaseListResponse:
    """List normalized historical records strictly restricted to staff/admin department scope."""
    scoped_dept = (
        actor.department_code
        if actor.role in {Role.OFFICER, Role.SUPERVISOR} and actor.department_code
        else None
    )
    return await import_service.list_cases(
        category_code=category_code,
        jurisdiction=jurisdiction,
        resolution_status=resolution_status,
        department_code=scoped_dept,
        limit=limit,
        offset=offset,
    )


@historical_router.get("/cases/{historical_case_id}", response_model=HistoricalCaseResponse)
async def get_historical_case(
    historical_case_id: str,
    actor: Annotated[
        ActorContext,
        Depends(require_roles(Role.OFFICER, Role.SUPERVISOR, Role.ADMIN)),
    ],
    import_service: Annotated[HistoricalImportService, Depends(get_historical_import_service)],
) -> HistoricalCaseResponse:
    """Retrieve a single sanitized historical case (department-scoped for officers/supervisors)."""
    scoped_dept = (
        actor.department_code
        if actor.role in {Role.OFFICER, Role.SUPERVISOR} and actor.department_code
        else None
    )
    return await import_service.get_case_detail(
        historical_case_id,
        caller_department_code=scoped_dept,
    )


@historical_router.post("/search", response_model=HistoricalEvidenceResponse)
async def search_historical_evidence(
    payload: HistoricalSearchRequest,
    request: Request,
    actor: Annotated[
        ActorContext,
        Depends(require_roles(Role.OFFICER, Role.SUPERVISOR, Role.ADMIN)),
    ],
    retrieval_service: Annotated[
        HistoricalRetrievalService, Depends(get_historical_retrieval_service)
    ],
) -> HistoricalEvidenceResponse:
    """Run pgvector semantic + structured RAG retrieval returning grounded evidence."""
    req_id = getattr(request.state, "request_id", None) or request_id_var.get()
    actor_ref = mask_identifier(actor.actor_id) if actor.is_confidential_masked else actor.actor_id
    scoped_dept = (
        actor.department_code
        if actor.role in {Role.OFFICER, Role.SUPERVISOR} and actor.department_code
        else None
    )
    pkg = await retrieval_service.retrieve_evidence(
        query_text=payload.query_text,
        actor_id=actor_ref,
        category_code=payload.category_code,
        subcategory_code=payload.subcategory_code,
        locality=payload.locality,
        jurisdiction=payload.jurisdiction,
        taluka=payload.taluka,
        resolution_status=payload.resolution_status,
        top_k=payload.top_k,
        min_similarity=payload.min_similarity,
        caller_department_code=scoped_dept,
        sensitive_mode=actor.is_confidential_masked,
        request_id=req_id,
    )
    return HistoricalEvidenceResponse.from_package(pkg)


@historical_router.post("/compare", response_model=HistoricalCompareResponse)
async def compare_historical_case(
    payload: HistoricalCompareRequest,
    request: Request,
    actor: Annotated[
        ActorContext,
        Depends(require_roles(Role.OFFICER, Role.SUPERVISOR, Role.ADMIN)),
    ],
    retrieval_service: Annotated[
        HistoricalRetrievalService, Depends(get_historical_retrieval_service)
    ],
    workflow_service: Annotated[ComplaintWorkflowService, Depends(get_complaint_workflow_service)],
) -> HistoricalCompareResponse:
    """Compare a grievance query or complaint ID directly with one historical precedent."""
    if payload.complaint_id:
        await workflow_service.enforce_complaint_department_scope(actor, payload.complaint_id)
    req_id = getattr(request.state, "request_id", None) or request_id_var.get()
    actor_ref = mask_identifier(actor.actor_id) if actor.is_confidential_masked else actor.actor_id
    return await retrieval_service.compare_with_case(
        payload,
        actor_id=actor_ref,
        caller_department_code=(
            actor.department_code
            if actor.role in {Role.OFFICER, Role.SUPERVISOR} and actor.department_code
            else None
        ),
        request_id=req_id,
    )
