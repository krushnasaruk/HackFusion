"""Observability service correlating AI/LangGraph, policy, and workflow telemetry."""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any

from app.core.config import Settings
from app.core.errors import NotFoundError
from app.infrastructure.observability import sanitize_error_detail, sanitize_trace_attributes
from app.interfaces.clock import Clock
from app.interfaces.telemetry import TelemetryRepository
from app.models.observability import TelemetryEventRecord
from app.schemas.observability import (
    ExecutionDetailResponse,
    ExecutionListResponse,
    ExecutionSpanResponse,
    ExecutionSummaryItem,
    ObservatoryEdgeResponse,
    ObservatoryNodeResponse,
    ObservatoryTopologyResponse,
)


@dataclass(frozen=True, slots=True)
class _NodeBlueprint:
    component_id: str
    label: str
    component_type: str
    purpose: str
    layer: int


_REAL_TOPOLOGY_NODES: tuple[_NodeBlueprint, ...] = (
    _NodeBlueprint(
        component_id="unified_intake",
        label="Unified Channel Intake",
        component_type="intake",
        purpose="Normalizes Telegram and Web grievance submissions into the shared backend intake.",
        layer=0,
    ),
    _NodeBlueprint(
        component_id="langgraph:detect_language",
        label="Language Detector",
        component_type="langgraph_node",
        purpose="Detects citizen language (EN/HI/MR) for multilingual intake and response.",
        layer=1,
    ),
    _NodeBlueprint(
        component_id="langgraph:extract_grievance",
        label="Grievance Extractor",
        component_type="langgraph_node",
        purpose="Extracts structured location, duration, and urgency hints from narrative text.",
        layer=2,
    ),
    _NodeBlueprint(
        component_id="langgraph:classify_category",
        label="Category Classifier",
        component_type="classifier",
        purpose="Proposes authoritative grievance category and confidence score via AI provider.",
        layer=3,
    ),
    _NodeBlueprint(
        component_id="ai_provider",
        label="AI Model Provider",
        component_type="llm_provider",
        purpose="Executes bounded structured inference without direct workflow authority.",
        layer=3,
    ),
    _NodeBlueprint(
        component_id="langgraph:validate_and_check_missing",
        label="Completeness Validator",
        component_type="langgraph_node",
        purpose="Checks required fields against configured bounds and requests clarification.",
        layer=4,
    ),
    _NodeBlueprint(
        component_id="langgraph:clarification",
        label="Clarification Generator",
        component_type="langgraph_node",
        purpose="Requests targeted follow-up details when location or narrative is incomplete.",
        layer=4,
    ),
    _NodeBlueprint(
        component_id="embedding_service",
        label="Embedding Generator",
        component_type="embedding",
        purpose="Generates 384-dim semantic vectors for duplicate and historical evidence lookup.",
        layer=4,
    ),
    _NodeBlueprint(
        component_id="historical_retrieval",
        label="Historical RAG Retriever",
        component_type="retrieval",
        purpose="Queries pgvector HNSW index for similar historical evidence (advisory only).",
        layer=5,
    ),
    _NodeBlueprint(
        component_id="pgvector_store",
        label="Supabase pgvector Store",
        component_type="vector_db",
        purpose="PostgreSQL 17 + pgvector 0.8.2 HNSW cosine-similarity store.",
        layer=5,
    ),
    _NodeBlueprint(
        component_id="langgraph:evaluate_policy",
        label="LangGraph Policy Gate",
        component_type="langgraph_node",
        purpose="Submits AI recommendations to the authoritative DeterministicPolicyEngine.",
        layer=5,
    ),
    _NodeBlueprint(
        component_id="deterministic_policy_engine",
        label="Deterministic Policy Engine",
        component_type="policy_engine",
        purpose="Authoritative rule evaluator blocking auto-rejection and enforcing routing.",
        layer=6,
    ),
    _NodeBlueprint(
        component_id="langgraph:human_review_check",
        label="Human Review Checkpoint",
        component_type="human_checkpoint",
        purpose="Enforces human officer review for sensitive, low-confidence, or unmapped cases.",
        layer=7,
    ),
    _NodeBlueprint(
        component_id="complaint_service",
        label="Complaint Service",
        component_type="backend_service",
        purpose="Persists authoritative complaints, policy decisions, and immutable audit logs.",
        layer=7,
    ),
    _NodeBlueprint(
        component_id="sla_prediction",
        label="SLA & Prioritization Engine",
        component_type="backend_service",
        purpose="Computes advisory SLA risk forecasts without overriding policy gates.",
        layer=8,
    ),
    _NodeBlueprint(
        component_id="notification_service",
        label="Unified Notification Service",
        component_type="notification",
        purpose="Delivers channel-bound notifications across In-App and Telegram.",
        layer=8,
    ),
)

_REAL_TOPOLOGY_EDGES: tuple[ObservatoryEdgeResponse, ...] = (
    ObservatoryEdgeResponse(
        edge_id="e_intake_lang",
        source="unified_intake",
        target="langgraph:detect_language",
        relation_type="workflow_transition",
        label="intake -> detect",
    ),
    ObservatoryEdgeResponse(
        edge_id="e_intake_complaint",
        source="unified_intake",
        target="complaint_service",
        relation_type="service_call",
        label="register",
    ),
    ObservatoryEdgeResponse(
        edge_id="e_lang_extract",
        source="langgraph:detect_language",
        target="langgraph:extract_grievance",
        relation_type="workflow_transition",
        label="extract",
    ),
    ObservatoryEdgeResponse(
        edge_id="e_extract_llm",
        source="langgraph:extract_grievance",
        target="ai_provider",
        relation_type="model_invocation",
        label="extract prompt",
    ),
    ObservatoryEdgeResponse(
        edge_id="e_extract_classify",
        source="langgraph:extract_grievance",
        target="langgraph:classify_category",
        relation_type="workflow_transition",
        label="classify",
    ),
    ObservatoryEdgeResponse(
        edge_id="e_classify_llm",
        source="langgraph:classify_category",
        target="ai_provider",
        relation_type="model_invocation",
        label="classify prompt",
    ),
    ObservatoryEdgeResponse(
        edge_id="e_classify_validate",
        source="langgraph:classify_category",
        target="langgraph:validate_and_check_missing",
        relation_type="workflow_transition",
        label="validate",
    ),
    ObservatoryEdgeResponse(
        edge_id="e_validate_clarify",
        source="langgraph:validate_and_check_missing",
        target="langgraph:clarification",
        relation_type="workflow_transition",
        label="needs details",
    ),
    ObservatoryEdgeResponse(
        edge_id="e_validate_policy_node",
        source="langgraph:validate_and_check_missing",
        target="langgraph:evaluate_policy",
        relation_type="workflow_transition",
        label="complete",
    ),
    ObservatoryEdgeResponse(
        edge_id="e_retrieval_embed",
        source="historical_retrieval",
        target="embedding_service",
        relation_type="model_invocation",
        label="embed 384d",
    ),
    ObservatoryEdgeResponse(
        edge_id="e_retrieval_pgvector",
        source="historical_retrieval",
        target="pgvector_store",
        relation_type="retrieval",
        label="cosine HNSW",
    ),
    ObservatoryEdgeResponse(
        edge_id="e_policy_node_engine",
        source="langgraph:evaluate_policy",
        target="deterministic_policy_engine",
        relation_type="policy_evaluation",
        label="evaluate",
    ),
    ObservatoryEdgeResponse(
        edge_id="e_policy_node_human",
        source="langgraph:evaluate_policy",
        target="langgraph:human_review_check",
        relation_type="human_checkpoint",
        label="review gate",
    ),
    ObservatoryEdgeResponse(
        edge_id="e_complaint_policy",
        source="complaint_service",
        target="deterministic_policy_engine",
        relation_type="policy_evaluation",
        label="authoritative gate",
    ),
    ObservatoryEdgeResponse(
        edge_id="e_complaint_retrieval",
        source="complaint_service",
        target="historical_retrieval",
        relation_type="retrieval",
        label="evidence lookup",
    ),
    ObservatoryEdgeResponse(
        edge_id="e_complaint_sla",
        source="complaint_service",
        target="sla_prediction",
        relation_type="service_call",
        label="predict SLA",
    ),
    ObservatoryEdgeResponse(
        edge_id="e_complaint_notify",
        source="complaint_service",
        target="notification_service",
        relation_type="notification",
        label="dispatch alert",
    ),
)


class ObservabilityService:
    """Coordinates telemetry persistence and Observatory graph/replay queries."""

    def __init__(
        self,
        *,
        telemetry_repo: TelemetryRepository,
        settings: Settings,
        clock: Clock,
    ) -> None:
        self._repo = telemetry_repo
        self._settings = settings
        self._clock = clock

    async def record_spans(self, events: Sequence[TelemetryEventRecord]) -> None:
        """Sanitize and persist execution spans without ever failing the primary workflow."""
        sanitized: list[TelemetryEventRecord] = []
        for ev in events:
            sanitized.append(
                TelemetryEventRecord(
                    event_id=ev.event_id,
                    execution_id=ev.execution_id,
                    correlation_id=ev.correlation_id,
                    complaint_id=ev.complaint_id,
                    span_id=ev.span_id,
                    parent_span_id=ev.parent_span_id,
                    component_id=ev.component_id,
                    component_type=ev.component_type,
                    event_type=ev.event_type,
                    status=ev.status,
                    provider_name=ev.provider_name,
                    model_name=ev.model_name,
                    latency_ms=ev.latency_ms,
                    prompt_tokens=ev.prompt_tokens,
                    completion_tokens=ev.completion_tokens,
                    total_tokens=ev.total_tokens,
                    input_summary=sanitize_trace_attributes(ev.input_summary),
                    output_summary=sanitize_trace_attributes(ev.output_summary),
                    error_code=ev.error_code,
                    error_detail=sanitize_error_detail(ev.error_detail),
                    started_at=ev.started_at,
                    completed_at=ev.completed_at,
                    created_at=ev.created_at,
                )
            )
        await self._repo.record_events(sanitized)

    def _component_provider_model(
        self,
        component_id: str,
    ) -> tuple[str | None, str | None, dict[str, Any]]:
        llm_nodes = {"ai_provider", "langgraph:extract_grievance", "langgraph:classify_category"}
        if component_id in llm_nodes:
            return (
                self._settings.ai_provider,
                self._settings.ai_model,
                {
                    "timeout_seconds": self._settings.ai_request_timeout_seconds,
                    "max_retries": self._settings.ai_max_retries,
                },
            )
        if component_id == "embedding_service":
            return (
                self._settings.embedding_provider,
                self._settings.embedding_model,
                {"dimensions": self._settings.embedding_dimensions},
            )
        if component_id == "deterministic_policy_engine":
            return (
                "internal",
                self._settings.policy_version,
                {
                    "confidence_threshold": self._settings.policy_confidence_threshold,
                    "default_human_review": self._settings.policy_default_human_review,
                },
            )
        if component_id == "pgvector_store":
            return (
                "supabase_postgres",
                "pgvector",
                {"backend": self._settings.resolved_persistence_backend},
            )
        if component_id == "notification_service":
            return (
                "internal",
                None,
                {
                    "telegram_active": self._settings.is_telegram_configured,
                    "whatsapp_provider": self._settings.whatsapp_provider,
                },
            )
        return ("internal", None, {})

    async def get_topology(self) -> ObservatoryTopologyResponse:
        """Return real architecture topology enriched with live persisted telemetry."""
        events = await self._repo.list_recent_events(limit=500)

        by_component: dict[str, list[TelemetryEventRecord]] = defaultdict(list)
        by_execution: dict[str, list[TelemetryEventRecord]] = defaultdict(list)
        for ev in events:
            by_component[ev.component_id].append(ev)
            by_execution[ev.execution_id].append(ev)

        upstream_map: dict[str, list[str]] = defaultdict(list)
        downstream_map: dict[str, list[str]] = defaultdict(list)
        for edge in _REAL_TOPOLOGY_EDGES:
            downstream_map[edge.source].append(edge.target)
            upstream_map[edge.target].append(edge.source)

        nodes: list[ObservatoryNodeResponse] = []
        for bp in _REAL_TOPOLOGY_NODES:
            comp_events = by_component.get(bp.component_id, [])
            exec_count = len(comp_events)
            err_count = sum(1 for e in comp_events if e.status == "failed")
            latencies = [e.latency_ms for e in comp_events if e.latency_ms is not None]
            avg_lat = round(sum(latencies) / len(latencies), 2) if latencies else None
            latest = comp_events[0] if comp_events else None
            err_rate = round(err_count / exec_count, 4) if exec_count > 0 else 0.0
            if exec_count == 0:
                health = "idle"
            elif (latest is not None and latest.status == "failed") or err_rate > 0.25:
                health = "degraded"
            else:
                health = "healthy"
            provider, model, cfg_meta = self._component_provider_model(bp.component_id)
            eff_provider = latest.provider_name if latest and latest.provider_name else provider
            nodes.append(
                ObservatoryNodeResponse(
                    component_id=bp.component_id,
                    label=bp.label,
                    component_type=bp.component_type,
                    purpose=bp.purpose,
                    layer=bp.layer,
                    provider=eff_provider,
                    model=(latest.model_name if latest and latest.model_name else model),
                    health=health,
                    execution_count=exec_count,
                    error_count=err_count,
                    error_rate=err_rate,
                    avg_latency_ms=avg_lat,
                    last_status=latest.status if latest else None,
                    last_executed_at=latest.started_at if latest else None,
                    upstream_ids=upstream_map.get(bp.component_id, []),
                    downstream_ids=downstream_map.get(bp.component_id, []),
                    config_metadata=cfg_meta,
                )
            )

        active_exec = 0
        completed_exec = 0
        failed_exec = 0
        for ex_events in by_execution.values():
            statuses = {e.status for e in ex_events}
            if "running" in statuses:
                active_exec += 1
            elif "failed" in statuses:
                failed_exec += 1
            else:
                completed_exec += 1

        prompt_vals = [e.prompt_tokens for e in events if e.prompt_tokens is not None]
        comp_vals = [e.completion_tokens for e in events if e.completion_tokens is not None]
        token_available = bool(prompt_vals or comp_vals)

        return ObservatoryTopologyResponse(
            nodes=nodes,
            edges=list(_REAL_TOPOLOGY_EDGES),
            total_executions=len(by_execution),
            active_executions=active_exec,
            completed_executions=completed_exec,
            failed_executions=failed_exec,
            total_prompt_tokens=sum(prompt_vals) if prompt_vals else None,
            total_completion_tokens=sum(comp_vals) if comp_vals else None,
            token_telemetry_available=token_available,
            cost_telemetry_available=False,
            checked_at=self._clock.now_utc(),
        )

    async def list_executions(
        self,
        *,
        limit: int = 25,
        complaint_id: str | None = None,
    ) -> ExecutionListResponse:
        """Return summarized correlated executions newest-first."""
        events = await self._repo.list_recent_events(limit=500, complaint_id=complaint_id)
        grouped: dict[str, list[TelemetryEventRecord]] = defaultdict(list)
        for ev in events:
            grouped[ev.execution_id].append(ev)

        summaries: list[ExecutionSummaryItem] = []
        for ex_id, ex_events in grouped.items():
            ex_sorted = sorted(ex_events, key=lambda e: e.started_at)
            statuses = {e.status for e in ex_sorted}
            agg_status = (
                "running"
                if "running" in statuses
                else ("failed" if "failed" in statuses else "completed")
            )
            latencies = [e.latency_ms for e in ex_sorted if e.latency_ms is not None]
            toks = [e.total_tokens for e in ex_sorted if e.total_tokens is not None]
            hr_values = [
                bool(e.output_summary["requires_human_review"])
                for e in ex_sorted
                if "requires_human_review" in e.output_summary
            ]
            comps: list[str] = []
            for e in ex_sorted:
                if e.component_id not in comps:
                    comps.append(e.component_id)
            summaries.append(
                ExecutionSummaryItem(
                    execution_id=ex_id,
                    correlation_id=ex_sorted[0].correlation_id,
                    complaint_id=next((e.complaint_id for e in ex_sorted if e.complaint_id), None),
                    status=agg_status,
                    span_count=len(ex_sorted),
                    components=comps,
                    total_latency_ms=round(sum(latencies), 2) if latencies else None,
                    total_tokens=sum(toks) if toks else None,
                    human_review_required=hr_values[-1] if hr_values else None,
                    started_at=ex_sorted[0].started_at,
                    completed_at=max(
                        (e.completed_at for e in ex_sorted if e.completed_at is not None),
                        default=None,
                    ),
                )
            )
        summaries.sort(key=lambda s: s.started_at, reverse=True)
        return ExecutionListResponse(items=summaries[:limit], total=len(summaries))

    async def get_execution_detail(self, execution_id: str) -> ExecutionDetailResponse:
        """Return ordered spans and traversed topology edges for replay and inspection."""
        events = await self._repo.get_execution_events(execution_id)
        if not events:
            raise NotFoundError(f"Execution trace '{execution_id}' was not found.")

        participating: list[str] = []
        for ev in events:
            if ev.component_id not in participating:
                participating.append(ev.component_id)

        part_set = set(participating)
        active_edges = [
            edge.edge_id
            for edge in _REAL_TOPOLOGY_EDGES
            if edge.source in part_set and edge.target in part_set
        ]

        policy_ev = next(
            (e for e in reversed(events) if e.component_id == "deterministic_policy_engine"),
            None,
        )
        hr_values = [
            bool(e.output_summary["requires_human_review"])
            for e in events
            if "requires_human_review" in e.output_summary
        ]
        statuses = {e.status for e in events}
        agg_status = (
            "running"
            if "running" in statuses
            else ("failed" if "failed" in statuses else "completed")
        )

        return ExecutionDetailResponse(
            execution_id=execution_id,
            correlation_id=events[0].correlation_id,
            complaint_id=next((e.complaint_id for e in events if e.complaint_id), None),
            status=agg_status,
            spans=[
                ExecutionSpanResponse(
                    event_id=str(e.event_id),
                    execution_id=e.execution_id,
                    correlation_id=e.correlation_id,
                    complaint_id=e.complaint_id,
                    span_id=e.span_id,
                    parent_span_id=e.parent_span_id,
                    component_id=e.component_id,
                    component_type=e.component_type,
                    event_type=e.event_type,
                    status=e.status,
                    provider_name=e.provider_name,
                    model_name=e.model_name,
                    latency_ms=e.latency_ms,
                    prompt_tokens=e.prompt_tokens,
                    completion_tokens=e.completion_tokens,
                    total_tokens=e.total_tokens,
                    input_summary=e.input_summary,
                    output_summary=e.output_summary,
                    error_code=e.error_code,
                    error_detail=e.error_detail,
                    started_at=e.started_at,
                    completed_at=e.completed_at,
                )
                for e in events
            ],
            active_edge_ids=active_edges,
            participating_components=participating,
            policy_summary=policy_ev.output_summary if policy_ev else None,
            human_review_required=hr_values[-1] if hr_values else None,
            started_at=events[0].started_at,
            completed_at=max(
                (e.completed_at for e in events if e.completed_at is not None),
                default=None,
            ),
        )
