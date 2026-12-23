"""Controlled AI grievance triage API endpoint (recommendations + policy gate only)."""

from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, Depends, File, Form, Request, UploadFile

from app.ai.services.ai_triage_service import AITriageService
from app.ai.stt import SpeechToTextProvider, validate_audio_upload
from app.api.dependencies import (
    get_ai_triage_service,
    get_app_settings,
    get_stt_provider,
    require_roles,
)
from app.core.config import Settings
from app.core.errors import ValidationAppError
from app.core.logging import request_id_var
from app.core.security import ActorContext, mask_identifier
from app.models.enums import Language, Role
from app.schemas.ai import AITriageRequest, AITriageResponse, VoiceTranscribeResponse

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


@router.post("/transcribe", response_model=VoiceTranscribeResponse)
async def transcribe_voice_grievance(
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
    stt_provider: Annotated[SpeechToTextProvider, Depends(get_stt_provider)],
    ai_triage_service: Annotated[AITriageService, Depends(get_ai_triage_service)],
    settings: Annotated[Settings, Depends(get_app_settings)],
    audio_file: Annotated[UploadFile, File(...)],
    language_hint: Annotated[Language | None, Form()] = None,
    duration_seconds: Annotated[float | None, Form()] = None,
) -> VoiceTranscribeResponse:
    """Transcribe citizen audio and generate a draft triage recommendation without auto-submit."""
    raw_bytes = await audio_file.read(settings.stt_max_file_bytes + 1)
    safe_name, safe_mime = validate_audio_upload(
        filename=audio_file.filename,
        content_type=audio_file.content_type,
        payload=raw_bytes,
        duration_seconds=duration_seconds,
        max_bytes=settings.stt_max_file_bytes,
        max_duration_seconds=settings.stt_max_duration_seconds,
    )
    stt_res = await stt_provider.transcribe(
        audio_bytes=raw_bytes,
        filename=safe_name,
        content_type=safe_mime,
        language_hint=language_hint,
        duration_seconds=duration_seconds,
    )
    transcript = stt_res.transcript.strip()
    triage_draft: AITriageResponse | None = None
    if len(transcript) >= settings.complaint_description_min_length:
        req_id = getattr(request.state, "request_id", None) or request_id_var.get()
        actor_ref = (
            mask_identifier(actor.actor_id) if actor.is_confidential_masked else actor.actor_id
        )
        triage_res = await ai_triage_service.run_triage(
            message=transcript[: settings.complaint_description_max_length],
            actor_id=actor_ref,
            language_hint=stt_res.detected_language or language_hint,
            protected_identity_ref=actor.actor_id,
            include_historical_evidence=(actor.role != Role.STUDENT),
            request_id=req_id,
        )
        triage_draft = AITriageResponse.from_result(triage_res)
        if actor.role == Role.STUDENT and triage_draft.historical_evidence is not None:
            triage_draft = triage_draft.model_copy(update={"historical_evidence": None})
    return VoiceTranscribeResponse(
        transcript=transcript,
        detected_language=stt_res.detected_language,
        provider_name=stt_res.provider_name,
        is_mock=stt_res.is_mock,
        duration_seconds=stt_res.duration_seconds,
        triage_draft=triage_draft,
    )
