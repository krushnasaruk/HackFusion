"""Controlled AI grievance triage API endpoint (recommendations + policy gate only)."""

from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, Depends, Request

from app.ai.services.ai_triage_service import AITriageService
from app.api.dependencies import get_ai_triage_service, get_app_settings, require_roles
from app.core.config import Settings
from app.core.errors import ValidationAppError
from app.core.logging import request_id_var
from app.core.security import ActorContext, mask_identifier
from app.models.enums import Role
from app.schemas.ai import AITriageRequest, AITriageResponse

router = APIRouter(prefix="/ai", tags=["ai"])


@router.post("/triage", response_model=AITriageResponse)
async def run_ai_triage(
    payload: AITriageRequest,
    request: Request,
    actor: Annotated[
        ActorContext,
        Depends(
            require_roles(
                Role.STUDENT,
                Role.OFFICER,
                Role.SUPERVISOR,
                Role.ADMIN,
                Role.AI_SYSTEM,
            )
        ),
    ],
    ai_triage_service: Annotated[AITriageService, Depends(get_ai_triage_service)],
    settings: Annotated[Settings, Depends(get_app_settings)],
) -> AITriageResponse:
    """Interpret grievance text, classify against master data, and invoke policy evaluation.

    Does NOT automatically create or submit complaints; citizen confirmation remains mandatory.
    """
    cleaned = payload.message.strip()
    if not cleaned:
        raise ValidationAppError(
            "Complaint message cannot be empty for triage.",
            code="empty_triage_message",
        )
    if len(cleaned) > settings.complaint_description_max_length:
        raise ValidationAppError(
            "Complaint message cannot exceed "
            f"{settings.complaint_description_max_length} characters.",
            code="description_too_long",
        )

    req_id = getattr(request.state, "request_id", None) or request_id_var.get()
    actor_ref = mask_identifier(actor.actor_id) if actor.is_confidential_masked else actor.actor_id
    result = await ai_triage_service.run_triage(
        message=cleaned,
        actor_id=actor_ref,
        language_hint=payload.language_hint,
        known_location=payload.known_location,
        known_duration=payload.known_duration,
        jurisdiction=payload.jurisdiction,
        taluka=payload.taluka,
        clarification_count=payload.clarification_count,
        asked_fields=tuple(payload.asked_fields),
        draft_ref=payload.draft_ref,
        protected_identity_ref=actor.actor_id,
        include_historical_evidence=(actor.role != Role.STUDENT),
        request_id=req_id,
    )
    resp = AITriageResponse.from_result(result)
    if actor.role == Role.STUDENT and resp.historical_evidence is not None:
        return resp.model_copy(update={"historical_evidence": None})
    return resp
