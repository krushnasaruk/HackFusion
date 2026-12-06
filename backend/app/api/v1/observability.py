"""RBAC-protected API endpoints for the AI Operations & Neural Network Observatory."""

from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, Depends, Query, Request

from app.api.dependencies import get_container, require_roles
from app.core.errors import AuthorizationError
from app.core.security import ActorContext
from app.models.enums import Role
from app.schemas.observability import (
    ExecutionDetailResponse,
    ExecutionListResponse,
    ObservatoryTopologyResponse,
)

router = APIRouter(prefix="/observability", tags=["observability"])


def _require_observability_access(actor: ActorContext) -> None:
    # Block department-scoped non-admins to prevent cross-department trace replay.
    if actor.role != Role.ADMIN and actor.department_code is not None:
        raise AuthorizationError(
            "Department-scoped accounts are not permitted to access AI observability traces."
        )


@router.get("/topology", response_model=ObservatoryTopologyResponse)
async def get_observatory_topology(
    request: Request,
    actor: Annotated[
        ActorContext,
        Depends(require_roles(Role.SUPERVISOR, Role.ADMIN)),
    ],
) -> ObservatoryTopologyResponse:
    """Return real system graph nodes, edges, and live component telemetry."""
    _require_observability_access(actor)
    container = get_container(request)
    return await container.observability_service.get_topology()


@router.get("/executions", response_model=ExecutionListResponse)
async def list_observatory_executions(
    request: Request,
    actor: Annotated[
        ActorContext,
        Depends(require_roles(Role.SUPERVISOR, Role.ADMIN)),
    ],
    limit: Annotated[int, Query(ge=1, le=100)] = 25,
    complaint_id: Annotated[str | None, Query()] = None,
) -> ExecutionListResponse:
    """List recent correlated AI and complaint workflow executions."""
    _require_observability_access(actor)
    container = get_container(request)
    return await container.observability_service.list_executions(
        limit=limit,
        complaint_id=complaint_id,
    )


@router.get("/executions/{execution_id}", response_model=ExecutionDetailResponse)
async def get_observatory_execution_detail(
    execution_id: str,
    request: Request,
    actor: Annotated[
        ActorContext,
        Depends(require_roles(Role.SUPERVISOR, Role.ADMIN)),
    ],
) -> ExecutionDetailResponse:
    """Retrieve complete span timeline and active graph path for one execution."""
    _require_observability_access(actor)
    container = get_container(request)
    return await container.observability_service.get_execution_detail(execution_id)
