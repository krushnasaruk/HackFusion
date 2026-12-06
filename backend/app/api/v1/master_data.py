"""Versioned master-data lookup and RBAC-restricted CSV ingestion endpoints."""

from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, Depends, Query, Request

from app.api.dependencies import get_master_data_service, require_roles
from app.core.errors import AuthorizationError
from app.core.logging import request_id_var
from app.core.security import ActorContext
from app.models.enums import Role
from app.schemas.master_data import (
    CategoryDetailResponse,
    CategoryListResponse,
    DepartmentItemResponse,
    DepartmentListResponse,
    MasterDataImportRequest,
    MasterDataImportSummary,
)
from app.services.master_data_service import MasterDataService

categories_router = APIRouter(prefix="/categories", tags=["master-data"])
departments_router = APIRouter(prefix="/departments", tags=["master-data"])
admin_master_data_router = APIRouter(prefix="/admin/master-data", tags=["master-data-admin"])


@categories_router.get("", response_model=CategoryListResponse)
async def list_categories(
    actor: Annotated[
        ActorContext,
        Depends(require_roles(Role.STUDENT, Role.OFFICER, Role.SUPERVISOR, Role.ADMIN)),
    ],
    master_service: Annotated[MasterDataService, Depends(get_master_data_service)],
    include_inactive: Annotated[bool, Query()] = False,
    limit: Annotated[int, Query(ge=1, le=200)] = 50,
    offset: Annotated[int, Query(ge=0)] = 0,
) -> CategoryListResponse:
    """List paginated active institutional (or temporary fallback) grievance categories."""
    if include_inactive and actor.role == Role.STUDENT:
        raise AuthorizationError("Students cannot list inactive grievance categories.")
    return await master_service.list_categories(
        include_inactive=include_inactive,
        limit=limit,
        offset=offset,
    )


@categories_router.get("/{category_code}", response_model=CategoryDetailResponse)
async def get_category_detail(
    category_code: str,
    actor: Annotated[
        ActorContext,
        Depends(require_roles(Role.STUDENT, Role.OFFICER, Role.SUPERVISOR, Role.ADMIN)),
    ],
    master_service: Annotated[MasterDataService, Depends(get_master_data_service)],
    include_inactive: Annotated[bool, Query()] = False,
) -> CategoryDetailResponse:
    """Retrieve category details; restrict assignee internals to staff roles."""
    if include_inactive and actor.role == Role.STUDENT:
        raise AuthorizationError("Students cannot inspect inactive grievance categories.")
    detail = await master_service.get_category_detail(
        category_code,
        include_inactive=include_inactive,
    )
    if actor.role == Role.STUDENT:
        sanitized_mappings = [
            m.model_copy(update={"default_assignee": None}) for m in detail.mappings
        ]
        return detail.model_copy(update={"mappings": sanitized_mappings})
    return detail


@departments_router.get("", response_model=DepartmentListResponse)
async def list_departments(
    actor: Annotated[
        ActorContext,
        Depends(require_roles(Role.OFFICER, Role.SUPERVISOR, Role.ADMIN)),
    ],
    master_service: Annotated[MasterDataService, Depends(get_master_data_service)],
    jurisdiction: Annotated[str | None, Query()] = None,
    taluka: Annotated[str | None, Query()] = None,
    include_inactive: Annotated[bool, Query()] = False,
    limit: Annotated[int, Query(ge=1, le=200)] = 50,
    offset: Annotated[int, Query(ge=0)] = 0,
) -> DepartmentListResponse:
    """List institutional departments with optional jurisdiction/taluka filters."""
    _ = actor
    return await master_service.list_departments(
        jurisdiction=jurisdiction,
        taluka=taluka,
        include_inactive=include_inactive,
        limit=limit,
        offset=offset,
    )


@departments_router.get("/{department_code}", response_model=DepartmentItemResponse)
async def get_department(
    department_code: str,
    actor: Annotated[
        ActorContext,
        Depends(require_roles(Role.OFFICER, Role.SUPERVISOR, Role.ADMIN)),
    ],
    master_service: Annotated[MasterDataService, Depends(get_master_data_service)],
) -> DepartmentItemResponse:
    """Retrieve department metadata by department code."""
    _ = actor
    return await master_service.get_department(department_code)


@admin_master_data_router.post("/validate", response_model=MasterDataImportSummary)
async def validate_master_data_csv(
    payload: MasterDataImportRequest,
    request: Request,
    actor: Annotated[ActorContext, Depends(require_roles(Role.ADMIN))],
    master_service: Annotated[MasterDataService, Depends(get_master_data_service)],
) -> MasterDataImportSummary:
    """Dry-run validate institutional category/department CSV files (Admin only)."""
    req_id = getattr(request.state, "request_id", None) or request_id_var.get()
    return await master_service.validate_or_import(
        payload,
        actor_id=actor.actor_id,
        force_dry_run=True,
        request_id=req_id,
    )


@admin_master_data_router.post("/import", response_model=MasterDataImportSummary)
async def import_master_data_csv(
    payload: MasterDataImportRequest,
    request: Request,
    actor: Annotated[ActorContext, Depends(require_roles(Role.ADMIN))],
    master_service: Annotated[MasterDataService, Depends(get_master_data_service)],
) -> MasterDataImportSummary:
    """Atomically validate and import institutional CSV files (Admin only)."""
    req_id = getattr(request.state, "request_id", None) or request_id_var.get()
    return await master_service.validate_or_import(
        payload,
        actor_id=actor.actor_id,
        force_dry_run=False,
        request_id=req_id,
    )
