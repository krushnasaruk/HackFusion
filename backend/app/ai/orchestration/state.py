"""Typed state schema passed through the controlled LangGraph triage DAG."""

from __future__ import annotations

from typing import Any, TypedDict
from uuid import UUID

from app.ai.models import (
    AITraceSpan,
    CategoryClassificationSuggestion,
    ClarificationPrompt,
    ConfidenceSource,
    StructuredGrievanceExtraction,
)
from app.ai.providers.base import CategoryCandidateContext
from app.models.enums import Language
from app.policy.models import PolicyDecision


class TriageGraphState(TypedDict, total=False):
    """Explicit state passed between LangGraph nodes without hidden side effects."""

    execution_id: UUID
    trace_id: str
    original_message: str
    language_hint: Language | None
    categories: tuple[CategoryCandidateContext, ...]
    prior_context: dict[str, Any]

    detected_language: Language
    language_uncertain: bool

    extraction: StructuredGrievanceExtraction | None
    classification: CategoryClassificationSuggestion | None
    confidence_source: ConfidenceSource

    missing_information: tuple[str, ...]
    pending_clarification_field: str | None
    requires_clarification: bool
    clarification: ClarificationPrompt | None
    clarification_count: int

    policy_decision: PolicyDecision | None
    policy_failed_closed: bool

    recommended_next_step: str
    fallback_to_manual: bool
    provider_error_code: str | None
    retry_count: int
    prompt_tokens: int
    completion_tokens: int
    total_tokens: int
    traces: list[AITraceSpan]
