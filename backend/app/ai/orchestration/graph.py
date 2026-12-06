"""Compiled LangGraph StateGraph wiring the controlled Phase 5 triage DAG."""

from __future__ import annotations

from typing import Any

from langgraph.graph import END, START, StateGraph

from app.ai.orchestration.edges import (
    route_after_extraction,
    route_after_policy,
    route_after_validation,
)
from app.ai.orchestration.nodes import TriageWorkflowNodes
from app.ai.orchestration.state import TriageGraphState
from app.ai.providers.base import AIModelProvider
from app.core.config import Settings
from app.services.policy_service import PolicyService


def build_triage_graph(
    *,
    provider: AIModelProvider,
    policy_service: PolicyService,
    settings: Settings,
) -> Any:
    """Compile the finite-step LangGraph triage workflow."""
    nodes = TriageWorkflowNodes(
        provider=provider,
        policy_service=policy_service,
        settings=settings,
    )
    builder: StateGraph[TriageGraphState] = StateGraph(TriageGraphState)
    builder.add_node("detect_language", nodes.detect_language)
    builder.add_node("extract_grievance", nodes.extract_grievance)
    builder.add_node("classify_category", nodes.classify_category)
    builder.add_node("validate_and_check_missing", nodes.validate_and_check_missing)
    builder.add_node("clarification", nodes.clarification)
    builder.add_node("evaluate_policy", nodes.evaluate_policy)
    builder.add_node("human_review_check", nodes.human_review_check)

    builder.add_edge(START, "detect_language")
    builder.add_edge("detect_language", "extract_grievance")
    builder.add_conditional_edges(
        "extract_grievance",
        route_after_extraction,
        {
            "classify_category": "classify_category",
            "fallback_end": END,
        },
    )
    builder.add_edge("classify_category", "validate_and_check_missing")
    builder.add_conditional_edges(
        "validate_and_check_missing",
        route_after_validation,
        {
            "clarification": "clarification",
            "evaluate_policy": "evaluate_policy",
            "fallback_end": END,
        },
    )
    builder.add_edge("clarification", END)
    builder.add_conditional_edges(
        "evaluate_policy",
        route_after_policy,
        {
            "human_review_check": "human_review_check",
            "policy_failed_end": END,
        },
    )
    builder.add_edge("human_review_check", END)

    return builder.compile()
