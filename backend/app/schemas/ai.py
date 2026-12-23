"""Request and response schemas for controlled AI grievance triage endpoints."""

from __future__ import annotations

from datetime import datetime
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field

from app.ai.models import (
    AIExecutionStatus,
    AITriageResult,
    ClarificationPrompt,
    ConfidenceSource,
    ExtractedLocation,
    TokenUsage,
)
from app.models.enums import Language, UrgencyLevel
from app.policy.models import DepartmentCandidate, PolicyDecision
from app.schemas.historical import HistoricalEvidenceResponse


class AITriageRequest(BaseModel):
    """Validated HTTP request invoking controlled AI grievance triage."""

    model_config = ConfigDict(extra="forbid")

    message: str = Field(min_length=1, max_length=5000)
    language_hint: Language | None = None
    known_location: str | None = Field(default=None, max_length=500)
    known_duration: str | None = Field(default=None, max_length=128)
    jurisdiction: str | None = Field(default=None, max_length=128)
    taluka: str | None = Field(default=None, max_length=128)
    clarification_count: int = Field(default=0, ge=0, le=5)
    asked_fields: list[str] = Field(default_factory=list, max_length=10)
    draft_ref: str | None = Field(default=None, max_length=128)


class AITriagePolicySummary(BaseModel):
    """Sanitized deterministic policy outcome attached to an AI triage recommendation."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    decision_id: UUID
    policy_version: str
    category_code: str | None = None
    subcategory_code: str | None = None
    selected_department: DepartmentCandidate | None = None
    sla_days: int | None = None
    requires_human_review: bool
    identity_hiding_required: bool
    sensitive: bool
    auto_resolution_allowed: bool
    decision_reasons: list[str]
    identity_protection_applied: bool

    @classmethod
    def from_decision(cls, decision: PolicyDecision) -> AITriagePolicySummary:
        """Build sanitized policy summary omitting protected requester details."""
        return cls(
            decision_id=decision.decision_id,
            policy_version=decision.policy_version,
            category_code=decision.category_code,
            subcategory_code=decision.subcategory_code,
            selected_department=decision.selected_department,
            sla_days=decision.sla_days,
            requires_human_review=decision.requires_human_review,
            identity_hiding_required=decision.identity_hiding_required,
            sensitive=decision.sensitive,
            auto_resolution_allowed=decision.auto_resolution_allowed,
            decision_reasons=list(decision.decision_reasons),
            identity_protection_applied=decision.identity_protection_applied,
        )


class AITriageResponse(BaseModel):
    """Sanitized structured AI recommendation without exposing prompts or secrets."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    execution_id: UUID
    trace_id: str
    status: AIExecutionStatus
    provider: str
    model: str
    prompt_version: str
    original_message: str
    detected_language: Language
    language_uncertain: bool
    summary: str | None = None
    suggested_category_code: str | None = None
    suggested_subcategory_code: str | None = None
    classification_confidence: float | None = None
    confidence_source: ConfidenceSource
    validated_against_master_data: bool = False
    location: ExtractedLocation | None = None
    suggested_urgency: UrgencyLevel | None = None
    reported_duration: str | None = None
    missing_information: list[str] = Field(default_factory=list)
    requires_clarification: bool
    clarification: ClarificationPrompt | None = None
    clarification_count: int
    policy_decision: AITriagePolicySummary | None = None
    recommended_next_step: str
    fallback_to_manual: bool
    error_code: str | None = None
    retry_count: int
    token_usage: TokenUsage
    historical_evidence: HistoricalEvidenceResponse | None = None
    complaint_created: bool = False
    created_at: datetime

    @classmethod
    def from_result(cls, result: AITriageResult) -> AITriageResponse:
        """Convert domain AITriageResult into citizen- and API-safe response DTO."""
        extraction = result.extraction
        classification = result.classification
        policy_summary = (
            AITriagePolicySummary.from_decision(result.policy_decision)
            if result.policy_decision is not None
            else None
        )
        return cls(
            execution_id=result.execution_id,
            trace_id=result.trace_id,
            status=result.status,
            provider=result.provider,
            model=result.model,
            prompt_version=result.prompt_version,
            original_message=result.original_message,
            detected_language=result.detected_language,
            language_uncertain=result.language_uncertain,
            summary=extraction.summary if extraction is not None else None,
            suggested_category_code=(
                classification.category_code if classification is not None else None
            ),
            suggested_subcategory_code=(
                classification.subcategory_code if classification is not None else None
            ),
            classification_confidence=(
                classification.confidence if classification is not None else None
            ),
            confidence_source=(
                classification.confidence_source
                if classification is not None
                else ConfidenceSource.NONE
            ),
            validated_against_master_data=(
                classification.validated_against_master_data
                if classification is not None
                else False
            ),
            location=extraction.location if extraction is not None else None,
            suggested_urgency=extraction.urgency if extraction is not None else None,
            reported_duration=extraction.reported_duration if extraction is not None else None,
            missing_information=(
                list(extraction.missing_information) if extraction is not None else []
            ),
            requires_clarification=result.requires_clarification,
            clarification=result.clarification,
            clarification_count=result.clarification_count,
            policy_decision=policy_summary,
            recommended_next_step=result.recommended_next_step,
            fallback_to_manual=result.fallback_to_manual,
            error_code=result.error_code,
            retry_count=result.retry_count,
            token_usage=result.token_usage,
            historical_evidence=(
                HistoricalEvidenceResponse.from_package(result.historical_evidence)
                if result.historical_evidence is not None
                else None
            ),
            complaint_created=False,
            created_at=result.created_at,
        )


class VoiceTranscribeResponse(BaseModel):
    """Response for voice-to-text transcription plus advisory AI triage draft."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    transcript: str
    detected_language: Language | None = None
    provider_name: str
    is_mock: bool = False
    duration_seconds: float | None = None
    triage_draft: AITriageResponse | None = None
