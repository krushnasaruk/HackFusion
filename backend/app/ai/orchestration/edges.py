"""Pure deterministic conditional edge routers for the LangGraph triage workflow."""

from __future__ import annotations

from typing import Literal

from app.ai.orchestration.state import TriageGraphState


def route_after_extraction(
    state: TriageGraphState,
) -> Literal["classify_category", "fallback_end"]:
    """Route to classification unless extraction failed and triggered safe manual fallback."""
    if state.get("fallback_to_manual") or state.get("extraction") is None:
        return "fallback_end"
    return "classify_category"


def route_after_validation(
    state: TriageGraphState,
) -> Literal["clarification", "evaluate_policy", "fallback_end"]:
    """Route to single-question clarification or deterministic policy evaluation."""
    if state.get("fallback_to_manual"):
        return "fallback_end"
    if state.get("requires_clarification"):
        return "clarification"
    return "evaluate_policy"


def route_after_policy(
    state: TriageGraphState,
) -> Literal["human_review_check", "policy_failed_end"]:
    """Fail closed immediately when the authoritative policy engine is unavailable."""
    if state.get("policy_failed_closed") or state.get("policy_decision") is None:
        return "policy_failed_end"
    return "human_review_check"
