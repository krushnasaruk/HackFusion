"""LangGraph node implementations with strict boundaries and fail-closed safety."""

from __future__ import annotations

import asyncio
import logging
import time
from collections.abc import Awaitable, Callable
from typing import Any, Literal, TypeVar

from pydantic import BaseModel

from app.ai.models import (
    AITraceSpan,
    CategoryClassificationSuggestion,
    ClarificationPrompt,
    ConfidenceSource,
    StructuredGrievanceExtraction,
)
from app.ai.orchestration.state import TriageGraphState
from app.ai.prompts import (
    CLASSIFICATION_PROMPT_TEMPLATE,
    CLASSIFICATION_PROMPT_VERSION,
    EXTRACTION_PROMPT_TEMPLATE,
    EXTRACTION_PROMPT_VERSION,
    build_clarification_question,
)
from app.ai.providers.base import (
    AIModelProvider,
    AIProviderError,
    AIProviderInvalidOutputError,
    AIProviderTimeoutError,
    AIProviderUnavailableError,
    CategoryCandidateContext,
    ProviderStructuredResult,
)
from app.ai.providers.mock import detect_language_heuristic
from app.core.config import Settings
from app.core.errors import ServiceUnavailableError
from app.core.logging import APP_LOGGER_NAME
from app.models.enums import ActorType, Language
from app.policy.models import PolicyEvaluationInput
from app.services.policy_service import PolicyService

_node_logger = logging.getLogger(f"{APP_LOGGER_NAME}.ai.nodes")

TModel = TypeVar("TModel", bound=BaseModel)

_NON_RETRYABLE_CODES = frozenset({"ai_triage_disabled", "ai_provider_not_configured"})


def _append_trace(
    state: TriageGraphState,
    *,
    node_name: str,
    status: str,
    started_perf: float,
    metadata: dict[str, Any] | None = None,
) -> list[AITraceSpan]:
    elapsed_ms = max(0.0, (time.perf_counter() - started_perf) * 1000.0)
    span = AITraceSpan(
        trace_id=state["trace_id"],
        execution_id=state["execution_id"],
        node_name=node_name,
        status=status,
        duration_ms=round(elapsed_ms, 3),
        metadata=metadata or {},
    )
    return [*state.get("traces", []), span]


async def _call_provider_bounded(
    *,
    provider: AIModelProvider,
    settings: Settings,
    task: Literal["extract", "classify"],
    prompt_version: str,
    system_prompt: str,
    input_payload: dict[str, Any],
    output_schema: type[TModel],
) -> tuple[ProviderStructuredResult[TModel], int]:
    max_retries = settings.ai_max_retries
    attempt = 0
    retries_used = 0
    while True:
        try:
            coro = provider.generate_structured(
                task=task,
                prompt_version=prompt_version,
                system_prompt=system_prompt,
                input_payload=input_payload,
                output_schema=output_schema,
            )
            result = await asyncio.wait_for(
                coro,
                timeout=settings.ai_request_timeout_seconds,
            )
            return result, retries_used
        except TimeoutError as exc:
            err: AIProviderError = AIProviderTimeoutError(
                "AI inference timed out after configured limit."
            )
            if attempt >= max_retries:
                raise err from exc
        except AIProviderUnavailableError as exc:
            if exc.code in _NON_RETRYABLE_CODES or attempt >= max_retries:
                raise
        except (AIProviderTimeoutError, AIProviderInvalidOutputError):
            if attempt >= max_retries:
                raise
        except AIProviderError:
            raise
        except Exception as exc:
            raise AIProviderUnavailableError("Unexpected AI provider failure.") from exc

        attempt += 1
        retries_used += 1


class TriageWorkflowNodes:
    """Explicit LangGraph nodes keeping AI logic separate from persistence and transport."""

    def __init__(
        self,
        *,
        provider: AIModelProvider,
        policy_service: PolicyService,
        settings: Settings,
    ) -> None:
        self._provider = provider
        self._policy_service = policy_service
        self._settings = settings

    async def detect_language(self, state: TriageGraphState) -> dict[str, Any]:
        """Detect input language (EN/HI/MR) while respecting uncertain fallback cleanly."""
        started = time.perf_counter()
        hint = state.get("language_hint")
        detected, uncertain = detect_language_heuristic(
            state["original_message"],
            fallback_hint=hint,
        )
        traces = _append_trace(
            state,
            node_name="detect_language",
            status="ok",
            started_perf=started,
            metadata={"language": detected.value, "uncertain": uncertain},
        )
        return {
            "detected_language": detected,
            "language_uncertain": uncertain,
            "traces": traces,
        }

    async def extract_grievance(self, state: TriageGraphState) -> dict[str, Any]:
        """Call provider to extract structured fields strictly validated via Pydantic."""
        started = time.perf_counter()
        prior = state.get("prior_context", {})
        categories = state.get("categories", ())
        serialized_categories = [
            {
                "category_code": c.category_code,
                "category_name": c.category_name,
                "subcategory_code": c.subcategory_code,
                "subcategory_name": c.subcategory_name,
                "is_sensitive": c.is_sensitive,
                "requires_identity_hiding": c.requires_identity_hiding,
                "is_temporary": c.is_temporary,
            }
            for c in categories
        ]
        payload = {
            "message": state["original_message"],
            "language_hint": state["detected_language"].value,
            "known_location": prior.get("known_location"),
            "known_duration": prior.get("known_duration"),
            "categories": serialized_categories,
        }

        try:
            result, retries = await _call_provider_bounded(
                provider=self._provider,
                settings=self._settings,
                task="extract",
                prompt_version=EXTRACTION_PROMPT_VERSION,
                system_prompt=EXTRACTION_PROMPT_TEMPLATE,
                input_payload=payload,
                output_schema=StructuredGrievanceExtraction,
            )
        except AIProviderError as exc:
            _node_logger.warning(
                "AI grievance extraction failed safely; falling back to manual workflow",
                extra={
                    "context": {"error_code": exc.code, "provider": self._provider.provider_name}
                },
            )
            traces = _append_trace(
                state,
                node_name="extract_grievance",
                status="fallback",
                started_perf=started,
                metadata={"error_code": exc.code},
            )
            return {
                "extraction": None,
                "fallback_to_manual": True,
                "provider_error_code": exc.code,
                "recommended_next_step": "manual_intake",
                "traces": traces,
            }

        usage = result.token_usage
        traces = _append_trace(
            state,
            node_name="extract_grievance",
            status="ok",
            started_perf=started,
            metadata={"retries": retries},
        )
        return {
            "extraction": result.parsed,
            "retry_count": state.get("retry_count", 0) + retries,
            "prompt_tokens": state.get("prompt_tokens", 0) + usage.prompt_tokens,
            "completion_tokens": state.get("completion_tokens", 0) + usage.completion_tokens,
            "total_tokens": state.get("total_tokens", 0) + usage.total_tokens,
            "traces": traces,
        }

    async def classify_category(self, state: TriageGraphState) -> dict[str, Any]:
        """Suggest category strictly validated against retrieved master-data catalogue."""
        started = time.perf_counter()
        extraction = state.get("extraction")
        if extraction is None:
            return {"fallback_to_manual": True, "recommended_next_step": "manual_intake"}

        categories = state.get("categories", ())
        serialized_categories = [
            {
                "category_code": c.category_code,
                "category_name": c.category_name,
                "subcategory_code": c.subcategory_code,
                "subcategory_name": c.subcategory_name,
                "is_sensitive": c.is_sensitive,
                "requires_identity_hiding": c.requires_identity_hiding,
                "is_temporary": c.is_temporary,
            }
            for c in categories
        ]
        payload = {
            "extraction": extraction.model_dump(mode="json"),
            "categories": serialized_categories,
        }

        try:
            result, retries = await _call_provider_bounded(
                provider=self._provider,
                settings=self._settings,
                task="classify",
                prompt_version=CLASSIFICATION_PROMPT_VERSION,
                system_prompt=CLASSIFICATION_PROMPT_TEMPLATE,
                input_payload=payload,
                output_schema=CategoryClassificationSuggestion,
            )
        except AIProviderError as exc:
            _node_logger.warning(
                "AI category classification failed cleanly; delegating category to human review",
                extra={"context": {"error_code": exc.code}},
            )
            traces = _append_trace(
                state,
                node_name="classify_category",
                status="unclassified",
                started_perf=started,
                metadata={"error_code": exc.code},
            )
            return {
                "classification": CategoryClassificationSuggestion(
                    category_code=None,
                    subcategory_code=None,
                    confidence=None,
                    confidence_source=ConfidenceSource.MISSING,
                    explanation="Category could not be classified; routed for manual selection.",
                    validated_against_master_data=False,
                    requires_human_review_reason=exc.code,
                ),
                "confidence_source": ConfidenceSource.MISSING,
                "provider_error_code": exc.code,
                "traces": traces,
            }

        validated = _validate_classification_against_master_data(
            suggestion=result.parsed,
            categories=categories,
            fallback_source=result.confidence_source,
        )
        usage = result.token_usage
        traces = _append_trace(
            state,
            node_name="classify_category",
            status="ok",
            started_perf=started,
            metadata={
                "suggested_category": validated.category_code,
                "validated": validated.validated_against_master_data,
            },
        )
        return {
            "classification": validated,
            "confidence_source": validated.confidence_source,
            "retry_count": state.get("retry_count", 0) + retries,
            "prompt_tokens": state.get("prompt_tokens", 0) + usage.prompt_tokens,
            "completion_tokens": state.get("completion_tokens", 0) + usage.completion_tokens,
            "total_tokens": state.get("total_tokens", 0) + usage.total_tokens,
            "traces": traces,
        }

    async def validate_and_check_missing(self, state: TriageGraphState) -> dict[str, Any]:
        """Validate extracted fields against existing draft context and bounded clarification."""
        started = time.perf_counter()
        extraction = state.get("extraction")
        if extraction is None:
            return {"fallback_to_manual": True, "recommended_next_step": "manual_intake"}

        prior = state.get("prior_context", {})
        clarification_count = int(prior.get("clarification_count", 0))
        asked_fields = {str(f).lower() for f in prior.get("asked_fields", ())}
        known_location = prior.get("known_location")

        missing: list[str] = []
        if len(state["original_message"].strip()) < self._settings.complaint_description_min_length:
            missing.append("description")
        has_location = bool(known_location) or (
            extraction.location.is_usable()
            and "Exact location" not in extraction.missing_information
        )
        if not has_location:
            missing.append("location")
        if extraction.language_uncertain and state.get("language_hint") is None:
            missing.append("language")

        # Preserve explicit extraction missing entries without duplicating supplied slots.
        for item in extraction.missing_information:
            lowered = item.lower()
            if "location" in lowered and has_location:
                continue
            if "duration" in lowered and (
                extraction.reported_duration is not None or prior.get("known_duration")
            ):
                continue
            norm_key = (
                "location"
                if "location" in lowered
                else ("reported_duration" if "duration" in lowered else lowered)
            )
            if norm_key not in missing:
                missing.append(norm_key)

        next_field: str | None = None
        for candidate in missing:
            if candidate.lower() not in asked_fields:
                next_field = candidate
                break

        can_ask = (
            next_field is not None
            and clarification_count < self._settings.ai_max_clarifications
            and not extraction.sensitive_content_detected
        )
        # Sensitive complaints should not trigger unnecessary intrusive follow-up questions;
        # allow a single clarifying turn only when no usable location has been provided yet.
        if (
            next_field == "location"
            and clarification_count < self._settings.ai_max_clarifications
            and not has_location
        ):
            can_ask = True

        traces = _append_trace(
            state,
            node_name="validate_and_check_missing",
            status="clarify" if can_ask else "proceed",
            started_perf=started,
            metadata={"missing": missing, "clarification_count": clarification_count},
        )
        return {
            "missing_information": tuple(missing),
            "pending_clarification_field": next_field if can_ask else None,
            "requires_clarification": can_ask,
            "clarification_count": clarification_count,
            "traces": traces,
        }

    async def clarification(self, state: TriageGraphState) -> dict[str, Any]:
        """Generate exactly one localized clarification question without losing draft state."""
        started = time.perf_counter()
        field = state.get("pending_clarification_field") or "location"
        lang = state.get("detected_language", Language.EN)
        turn = int(state.get("clarification_count", 0)) + 1
        prompt_text = build_clarification_question(field=field, language=lang)
        clarification_obj = ClarificationPrompt(
            field=field,
            question=prompt_text,
            language=lang,
            turn_number=turn,
        )
        traces = _append_trace(
            state,
            node_name="clarification",
            status="ok",
            started_perf=started,
            metadata={"field": field, "turn": turn},
        )
        return {
            "clarification": clarification_obj,
            "requires_clarification": True,
            "clarification_count": turn,
            "recommended_next_step": "clarify",
            "traces": traces,
        }

    async def evaluate_policy(self, state: TriageGraphState) -> dict[str, Any]:
        """Invoke authoritative Phase 4 PolicyService (AI never decides permissions itself)."""
        started = time.perf_counter()
        extraction = state.get("extraction")
        classification = state.get("classification")
        prior = state.get("prior_context", {})

        loc = extraction.location if extraction is not None else None
        jurisdiction = (loc.jurisdiction if loc is not None else None) or (
            str(prior["jurisdiction"]) if prior.get("jurisdiction") else None
        )
        taluka = (loc.taluka if loc is not None else None) or (
            str(prior["taluka"]) if prior.get("taluka") else None
        )

        # Pass category_code into PolicyService; unvalidated or fallback categories
        # without an authoritative policy row are handled fail-closed by PolicyService.
        eval_input = PolicyEvaluationInput(
            complaint_id=prior.get("complaint_id"),
            category_code=classification.category_code if classification else None,
            subcategory_code=classification.subcategory_code if classification else None,
            jurisdiction=jurisdiction,
            taluka=taluka,
            classification_confidence=classification.confidence if classification else None,
            requested_by_actor_id=str(prior.get("actor_id", "system:ai_triage")),
            requested_by_actor_type=ActorType.AI_SYSTEM,
            requested_by_component_id="ai_triage_orchestrator",
            protected_identity_ref=prior.get("protected_identity_ref"),
        )
        try:
            decision = await self._policy_service.evaluate(
                eval_input,
                request_id=prior.get("request_id"),
            )
        except ServiceUnavailableError as exc:
            _node_logger.error(
                "Policy engine unavailable during AI triage; failing closed",
                extra={"context": {"error_code": exc.code}},
            )
            traces = _append_trace(
                state,
                node_name="evaluate_policy",
                status="failed_closed",
                started_perf=started,
                metadata={"error_code": exc.code},
            )
            return {
                "policy_decision": None,
                "policy_failed_closed": True,
                "provider_error_code": exc.code,
                "recommended_next_step": "policy_blocked",
                "traces": traces,
            }

        traces = _append_trace(
            state,
            node_name="evaluate_policy",
            status="ok",
            started_perf=started,
            metadata={
                "decision_id": str(decision.decision_id),
                "requires_human_review": decision.requires_human_review,
            },
        )
        return {
            "policy_decision": decision,
            "policy_failed_closed": False,
            "traces": traces,
        }

    async def human_review_check(self, state: TriageGraphState) -> dict[str, Any]:
        """Finalize citizen-review guidance honoring deterministic PolicyDecision."""
        started = time.perf_counter()
        decision = state.get("policy_decision")
        if decision is None:
            return {
                "policy_failed_closed": True,
                "recommended_next_step": "policy_blocked",
            }
        traces = _append_trace(
            state,
            node_name="human_review_check",
            status="ok",
            started_perf=started,
            metadata={
                "requires_human_review": decision.requires_human_review,
                "sensitive": decision.sensitive,
                "identity_hiding_required": decision.identity_hiding_required,
            },
        )
        return {
            "recommended_next_step": "citizen_review",
            "traces": traces,
        }


def _validate_classification_against_master_data(
    *,
    suggestion: CategoryClassificationSuggestion,
    categories: tuple[CategoryCandidateContext, ...],
    fallback_source: ConfidenceSource,
) -> CategoryClassificationSuggestion:
    """Ensure AI suggested categories actually exist in active master data (no invented codes)."""
    if suggestion.category_code is None:
        return CategoryClassificationSuggestion(
            category_code=None,
            subcategory_code=None,
            confidence=None,
            confidence_source=ConfidenceSource.MISSING,
            explanation=suggestion.explanation or "No category matched master catalogue.",
            validated_against_master_data=False,
            requires_human_review_reason="no_category_suggested",
        )

    matched: CategoryCandidateContext | None = None
    exact_sub_matched = False
    for cat in categories:
        if cat.category_code.lower() != suggestion.category_code.lower():
            continue
        if (
            suggestion.subcategory_code
            and cat.subcategory_code
            and cat.subcategory_code.lower() == suggestion.subcategory_code.lower()
        ):
            matched = cat
            exact_sub_matched = True
            break
        if matched is None or cat.subcategory_code is None:
            matched = cat

    if matched is None:
        return CategoryClassificationSuggestion(
            category_code=None,
            subcategory_code=None,
            confidence=None,
            confidence_source=ConfidenceSource.MISSING,
            explanation=("Suggested category code is absent or inactive in master data; rejected."),
            validated_against_master_data=False,
            requires_human_review_reason="category_not_in_master_data",
        )

    resolved_sub = (
        matched.subcategory_code
        if (
            exact_sub_matched
            or (not suggestion.subcategory_code and matched.subcategory_code is None)
        )
        else None
    )

    if matched.is_temporary:
        return CategoryClassificationSuggestion(
            category_code=matched.category_code,
            subcategory_code=None,
            confidence=suggestion.confidence,
            confidence_source=(
                suggestion.confidence_source
                if suggestion.confidence is not None
                else fallback_source
            ),
            explanation=suggestion.explanation,
            validated_against_master_data=False,
            requires_human_review_reason="temporary_catalogue_requires_human_review",
        )

    return CategoryClassificationSuggestion(
        category_code=matched.category_code,
        subcategory_code=resolved_sub,
        confidence=suggestion.confidence,
        confidence_source=(
            suggestion.confidence_source if suggestion.confidence is not None else fallback_source
        ),
        explanation=suggestion.explanation,
        validated_against_master_data=True,
        requires_human_review_reason=None,
    )


NodeFn = Callable[[TriageGraphState], Awaitable[dict[str, Any]]]
