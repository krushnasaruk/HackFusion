"""Unified channel-agnostic intake service shared across Telegram, WhatsApp, and future adapters.

All channel adapters delegate validation, AI triage orchestration, grievance registration,
status lookups, and post-submission updates through this single service wrapping
ComplaintService and AITriageService so there is never duplicate business logic.
"""

from __future__ import annotations

from collections.abc import Sequence

from app.ai.models import AITriageResult
from app.ai.services.ai_triage_service import AITriageService
from app.core.config import Settings
from app.core.security import mask_identifier
from app.interfaces.clock import Clock
from app.models.complaint import CategoryOption, ComplaintRecord
from app.models.enums import Channel, Language, UrgencyLevel
from app.schemas.complaint import ComplaintCreateRequest
from app.services.complaint_service import ComplaintService


class UnifiedChannelIntakeService:
    """Shared grievance intake orchestrator used uniformly by all messaging channels."""

    def __init__(
        self,
        *,
        complaint_service: ComplaintService,
        clock: Clock,
        settings: Settings,
        ai_triage_service: AITriageService | None = None,
    ) -> None:
        self._complaint_service = complaint_service
        self._clock = clock
        self._settings = settings
        self._ai_triage_service = ai_triage_service

    @property
    def has_ai_triage(self) -> bool:
        """Return True when AITriageService is wired."""
        return self._ai_triage_service is not None

    async def list_categories(self) -> Sequence[CategoryOption]:
        """List active institutional or fallback grievance categories."""
        return await self._complaint_service.list_categories()

    async def resolve_category(
        self,
        category_code: str,
        *,
        subcategory_code: str | None = None,
    ) -> CategoryOption | None:
        """Resolve an active category option by code (and optional subcategory code)."""
        return await self._complaint_service.resolve_category(
            category_code,
            subcategory_code=subcategory_code,
        )

    def validate_description(self, raw_text: str) -> str:
        """Validate grievance description via authoritative ComplaintService rules."""
        return self._complaint_service.validate_description(raw_text)

    def validate_location(self, raw_text: str) -> str:
        """Validate grievance location via authoritative ComplaintService rules."""
        return self._complaint_service.validate_location(raw_text)

    async def run_channel_ai_triage(
        self,
        *,
        channel: Channel,
        user_key: str,
        message: str,
        language_hint: Language | None = None,
        known_location: str | None = None,
        known_duration: str | None = None,
        clarification_count: int = 0,
        asked_fields: tuple[str, ...] = (),
        ai_triage_override: AITriageService | None = None,
        request_id: str | None = None,
    ) -> AITriageResult | None:
        """Invoke shared LangGraph + PolicyService AI triage without exposing staff RAG."""
        target_ai = (
            ai_triage_override if ai_triage_override is not None else self._ai_triage_service
        )
        if target_ai is None:
            return None
        masked_user = mask_identifier(user_key)
        return await target_ai.run_triage(
            message=message,
            actor_id=f"{channel.value}:{masked_user}",
            language_hint=language_hint,
            known_location=known_location,
            known_duration=known_duration,
            clarification_count=clarification_count,
            asked_fields=asked_fields,
            draft_ref=f"{channel.value}:{masked_user}",
            protected_identity_ref=user_key,
            include_historical_evidence=False,
            request_id=request_id,
        )

    async def submit_confirmed_complaint(
        self,
        *,
        originating_channel: Channel,
        channel_user_ref: str,
        language: Language,
        category_code: str,
        description: str,
        location: str,
        urgency: UrgencyLevel,
        subcategory_code: str | None = None,
        idempotency_key: str | None = None,
        ai_decision_id: str | None = None,
        original_message: str | None = None,
        classification_confidence: float | None = None,
        request_id: str | None = None,
    ) -> ComplaintRecord:
        """Submit an explicitly confirmed complaint through the central ComplaintService."""
        payload = ComplaintCreateRequest(
            originating_channel=originating_channel,
            channel_user_ref=channel_user_ref,
            language=language,
            category_code=category_code,
            subcategory_code=subcategory_code,
            description=description,
            location=location,
            urgency=urgency,
            confirmed_by_submitter=True,
            idempotency_key=idempotency_key,
            ai_decision_id=ai_decision_id,
            original_message=original_message,
            classification_confidence=classification_confidence,
        )
        return await self._complaint_service.create_complaint(payload, request_id=request_id)

    async def get_status_for_user(
        self,
        *,
        complaint_id: str,
        originating_channel: Channel,
        channel_user_ref: str,
    ) -> ComplaintRecord:
        """Retrieve a single complaint strictly owned by the channel user."""
        return await self._complaint_service.get_status_for_channel_user(
            complaint_id=complaint_id,
            originating_channel=originating_channel,
            channel_user_ref=channel_user_ref,
        )

    async def list_for_user(
        self,
        *,
        originating_channel: Channel,
        channel_user_ref: str,
        limit: int = 50,
    ) -> Sequence[ComplaintRecord]:
        """List recent complaints strictly owned by the channel user."""
        return await self._complaint_service.list_for_channel_user(
            originating_channel=originating_channel,
            channel_user_ref=channel_user_ref,
            limit=limit,
        )
