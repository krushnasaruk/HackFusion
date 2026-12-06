"""Typed Pydantic schemas and safety validators for controlled AI triage outputs."""

from __future__ import annotations

import math
import re
from datetime import UTC, datetime
from enum import StrEnum
from typing import Any
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, field_validator

from app.models.enums import Language, UrgencyLevel
from app.models.historical import HistoricalEvidencePackage
from app.policy.models import PolicyDecision

_UNSAFE_MODEL_OUTPUT_PATTERN = re.compile(
    r"(<\s*script|javascript:|https?://|;\s*(?:drop|delete|insert|update|alter)\s+|"
    r"--\s*$|/\*|\*/|\$\(|\`)",
    re.IGNORECASE,
)


def validate_safe_model_text(value: str, *, field_name: str = "model_output") -> str:
    """Reject HTML script tags, injected URLs, shell substitutions, and SQL fragments."""
    cleaned = value.strip()
    if _UNSAFE_MODEL_OUTPUT_PATTERN.search(cleaned):
        raise ValueError(
            f"Untrusted model output in '{field_name}' contains disallowed URL, "
            "script, or command sequence."
        )
    return cleaned


class AIExecutionStatus(StrEnum):
    """Lifecycle outcome of a single controlled AI triage execution."""

    COMPLETED = "completed"
    NEEDS_CLARIFICATION = "needs_clarification"
    FALLBACK_TO_MANUAL = "fallback_to_manual"
    FAILED_CLOSED = "failed_closed"
    DISABLED = "disabled"


class ConfidenceSource(StrEnum):
    """Explicit provenance for classification confidence values."""

    MOCK_DETERMINISTIC = "mock_deterministic"
    MODEL_REPORTED = "model_reported"
    MISSING = "missing"
    NONE = "none"


class TokenUsage(BaseModel):
    """Provider token usage metrics when supplied."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    prompt_tokens: int = Field(default=0, ge=0)
    completion_tokens: int = Field(default=0, ge=0)
    total_tokens: int = Field(default=0, ge=0)


class ExtractedLocation(BaseModel):
    """Structured location slots extracted without fabricating unavailable details."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    locality: str | None = Field(default=None, max_length=128)
    landmark: str | None = Field(default=None, max_length=160)
    taluka: str | None = Field(default=None, max_length=128)
    jurisdiction: str | None = Field(default=None, max_length=128)

    @field_validator("locality", "landmark", "taluka", "jurisdiction")
    @classmethod
    def _clean_safe_location_slot(cls, value: str | None) -> str | None:
        if value is None:
            return None
        cleaned = validate_safe_model_text(value, field_name="location")
        return cleaned if cleaned else None

    def is_usable(self) -> bool:
        """Return True if at least one concrete locality or landmark slot was extracted."""
        return bool(self.locality or self.landmark or self.taluka or self.jurisdiction)

    def formatted(self) -> str | None:
        """Join extracted location components without adding synthetic placeholders."""
        parts = [
            p
            for p in (self.landmark, self.locality, self.taluka, self.jurisdiction)
            if p is not None
        ]
        if not parts:
            return None
        deduped = list(dict.fromkeys(parts))
        return ", ".join(deduped)[:200]


class StructuredGrievanceExtraction(BaseModel):
    """Validated structured extraction produced by the grievance-understanding step."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    language: Language
    language_uncertain: bool = False
    summary: str = Field(min_length=1, max_length=500)
    description: str = Field(min_length=1, max_length=2500)
    category_candidate: str | None = Field(default=None, max_length=64)
    subcategory_candidate: str | None = Field(default=None, max_length=64)
    location: ExtractedLocation = Field(default_factory=ExtractedLocation)
    urgency: UrgencyLevel = UrgencyLevel.NORMAL
    reported_duration: str | None = Field(default=None, max_length=128)
    missing_information: tuple[str, ...] = ()
    requires_clarification: bool = False
    sensitive_content_detected: bool = False

    @field_validator("summary", "description")
    @classmethod
    def _validate_safe_text(cls, value: str) -> str:
        cleaned = validate_safe_model_text(value, field_name="summary_or_description")
        if not cleaned:
            raise ValueError("Extracted summary and description must be non-empty.")
        return cleaned

    @field_validator("category_candidate", "subcategory_candidate", "reported_duration")
    @classmethod
    def _clean_optional_safe(cls, value: str | None) -> str | None:
        if value is None:
            return None
        cleaned = validate_safe_model_text(value, field_name="candidate_field")
        return cleaned if cleaned else None

    @field_validator("missing_information")
    @classmethod
    def _validate_missing_items(cls, values: tuple[str, ...]) -> tuple[str, ...]:
        cleaned: list[str] = []
        for item in values:
            safe = validate_safe_model_text(item, field_name="missing_information")
            if safe:
                cleaned.append(safe)
        return tuple(dict.fromkeys(cleaned))


class CategoryClassificationSuggestion(BaseModel):
    """Validated category classification recommendation constrained to known master data."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    category_code: str | None = Field(default=None, max_length=64)
    subcategory_code: str | None = Field(default=None, max_length=64)
    confidence: float | None = Field(default=None, ge=0.0, le=1.0)
    confidence_source: ConfidenceSource = ConfidenceSource.MISSING
    explanation: str = Field(default="", max_length=400)
    validated_against_master_data: bool = False
    requires_human_review_reason: str | None = Field(default=None, max_length=256)

    @field_validator("category_code", "subcategory_code")
    @classmethod
    def _clean_code(cls, value: str | None) -> str | None:
        if value is None:
            return None
        cleaned = validate_safe_model_text(value, field_name="category_code").lower()
        return cleaned if cleaned else None

    @field_validator("explanation", "requires_human_review_reason")
    @classmethod
    def _validate_safe_explanation(cls, value: str | None) -> str | None:
        if value is None:
            return None
        return validate_safe_model_text(value, field_name="explanation")

    @field_validator("confidence")
    @classmethod
    def _validate_finite(cls, value: float | None) -> float | None:
        if value is not None and not math.isfinite(value):
            raise ValueError("confidence must be finite.")
        return value


class ClarificationPrompt(BaseModel):
    """Single focused multilingual clarification question requested before review."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    field: str = Field(min_length=1, max_length=64)
    question: str = Field(min_length=5, max_length=300)
    language: Language
    turn_number: int = Field(ge=1)

    @field_validator("field", "question")
    @classmethod
    def _validate_question(cls, value: str) -> str:
        return validate_safe_model_text(value, field_name="clarification")


class AITraceSpan(BaseModel):
    """Local Langfuse-compatible execution span recorded without requiring remote creds."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    trace_id: str
    execution_id: UUID
    node_name: str
    status: str
    duration_ms: float = Field(ge=0.0)
    metadata: dict[str, Any] = Field(default_factory=dict)


class AITriageResult(BaseModel):
    """Complete result returned by the controlled AI triage workflow."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    execution_id: UUID
    trace_id: str
    status: AIExecutionStatus
    provider: str
    model: str
    prompt_version: str
    original_message: str
    detected_language: Language
    language_uncertain: bool = False
    extraction: StructuredGrievanceExtraction | None = None
    classification: CategoryClassificationSuggestion | None = None
    clarification: ClarificationPrompt | None = None
    requires_clarification: bool = False
    clarification_count: int = Field(default=0, ge=0)
    policy_decision: PolicyDecision | None = None
    recommended_next_step: str
    fallback_to_manual: bool = False
    error_code: str | None = None
    retry_count: int = Field(default=0, ge=0)
    token_usage: TokenUsage = Field(default_factory=TokenUsage)
    traces: tuple[AITraceSpan, ...] = ()
    historical_evidence: HistoricalEvidencePackage | None = None
    created_at: datetime

    @field_validator("created_at")
    @classmethod
    def _ensure_utc(cls, value: datetime) -> datetime:
        if value.tzinfo is None or value.utcoffset() is None:
            raise ValueError("created_at must be timezone-aware.")
        return value.astimezone(UTC)
