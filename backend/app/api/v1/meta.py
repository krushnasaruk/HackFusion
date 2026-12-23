"""System metadata and fail-closed RBAC verification endpoints."""

from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, Depends

from app.api.dependencies import (
    get_app_settings,
    get_clock,
    get_observability_tracer,
    require_roles,
)
from app.core.config import Settings
from app.core.security import ActorContext, mask_identifier
from app.interfaces.clock import Clock
from app.interfaces.observability import ObservabilityTracer
from app.models.enums import Environment, Language, Role
from app.models.ids import COMPLAINT_ID_FORMAT_SPEC
from app.schemas.system import ActorContextResponse, ServiceMetaResponse

router = APIRouter(tags=["system"])


@router.get("/meta", response_model=ServiceMetaResponse)
async def get_service_metadata(
    settings: Annotated[Settings, Depends(get_app_settings)],
    clock: Annotated[Clock, Depends(get_clock)],
    tracer: Annotated[ObservabilityTracer, Depends(get_observability_tracer)],
) -> ServiceMetaResponse:
    """Return service metadata and canonical Phase 1 platform constants."""
    return ServiceMetaResponse(
        service=settings.app_name,
        version=settings.app_version,
        environment=settings.environment,
        phase=1,
        supported_languages=[Language.EN, Language.HI, Language.MR],
        complaint_id_format=COMPLAINT_ID_FORMAT_SPEC,
        observability_enabled=tracer.is_enabled(),
        demo_mode_available=(
            settings.environment != Environment.PRODUCTION
            and settings.auth_demo_accounts_enabled
        ),
        timestamp=clock.now_utc(),
    )


@router.get("/auth/context", response_model=ActorContextResponse)
async def get_authenticated_context(
    actor: Annotated[
        ActorContext,
        Depends(require_roles(Role.STUDENT, Role.OFFICER, Role.SUPERVISOR, Role.ADMIN)),
    ],
) -> ActorContextResponse:
    """Return current authenticated caller context, enforcing fail-closed RBAC."""
    exposed_id = mask_identifier(actor.actor_id) if actor.is_confidential_masked else actor.actor_id
    return ActorContextResponse(
        actor_id=exposed_id,
        role=actor.role,
        is_confidential_masked=actor.is_confidential_masked,
        scopes=list(actor.scopes),
    )
