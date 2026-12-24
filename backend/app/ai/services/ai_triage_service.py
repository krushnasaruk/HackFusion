"""Controlled AI triage orchestration service binding LangGraph, policy, and auditing."""

from __future__ import annotations

import logging
from typing import Any
from uuid import uuid4

from app.ai.models import (
    AIExecutionStatus,
    AITriageResult,
    CategoryClassificationSuggestion,
    ConfidenceSource,
    TokenUsage,
)
from app.ai.orchestration.graph import build_triage_graph
from app.ai.orchestration.state import TriageGraphState
from app.ai.prompts import PROMPT_BUNDLE_VERSION
from app.ai.providers.base import AIModelProvider, CategoryCandidateContext
from app.ai.providers.mock import detect_language_heuristic
from app.core.config import Settings
from app.core.errors import ServiceUnavailableError, ValidationAppError
from app.core.logging import APP_LOGGER_NAME
from app.core.security import mask_identifier
from app.embeddings.providers.base import EmbeddingProviderError
from app.historical.services.retrieval_service import HistoricalRetrievalService
from app.interfaces.audit import AuditSink
from app.interfaces.clock import Clock
from app.interfaces.complaint import CategoryRepository
from app.interfaces.master_data import MasterDataRepository
from app.interfaces.observability import ObservabilityTracer
from app.models.audit import AuditEntry
from app.models.enums import ActorType, Language
from app.models.observability import SpanStatus, TelemetryEventRecord
from app.services.observability_service import ObservabilityService
from app.services.policy_service import PolicyService

# Workflow step outcomes that mean the step did not produce a usable result.
_FAILED_STEP_STATUSES = frozenset({"fallback", "unclassified", "failed_closed"})

_ai_service_logger = logging.getLogger(f"{APP_LOGGER_NAME}.ai.service")

AI_TRIAGE_COMPONENT_ID = "ai_triage_service"


class AITriageService:
    """Authoritative backend coordinator for controlled conversational grievance triage."""

    def __init__(
        self,
        *,
        provider: AIModelProvider,
        master_repo: MasterDataRepository,
        legacy_category_repo: CategoryRepository,
        policy_service: PolicyService,
        audit_sink: AuditSink,
        clock: Clock,
        settings: Settings,
        tracer: ObservabilityTracer | None = None,
        historical_retrieval_service: HistoricalRetrievalService | None = None,
        observability_service: ObservabilityService | None = None,
    ) -> None:
        self._provider = provider
        self._master_repo = master_repo
        self._legacy_repo = legacy_category_repo
        self._policy_service = policy_service
        self._audit_sink = audit_sink
        self._clock = clock
        self._settings = settings
        self._tracer = tracer
        self._historical_retrieval = historical_retrieval_service
        self._observability = observability_service

    async def _load_active_categories(self) -> tuple[CategoryCandidateContext, ...]:
        if await self._master_repo.has_authoritative_categories():
            rows = await self._master_repo.list_grievance_categories(
                active_only=True,
                limit=self._settings.master_data_import_max_rows,
                offset=0,
            )
            return tuple(
                CategoryCandidateContext(
                    category_code=r.category_code,
                    category_name=r.category_name,
                    subcategory_code=r.subcategory_code,
                    subcategory_name=r.subcategory_name,
                    description=r.description,
                    is_sensitive=r.is_sensitive,
                    requires_identity_hiding=r.requires_identity_hiding,
                    is_temporary=False,
                )
                for r in rows
            )

        legacy = await self._legacy_repo.list_categories()
        return tuple(
            CategoryCandidateContext(
                category_code=item.code,
                category_name=item.label_for(Language.EN),
                subcategory_code=None,
                subcategory_name=None,
                description="Temporary Phase 2 fallback category awaiting master-data CSV import.",
                is_sensitive=False,
                requires_identity_hiding=False,
                is_temporary=True,
            )
            for item in legacy
        )

    async def run_triage(
        self,
        *,
        message: str,
        actor_id: str,
        language_hint: Language | None = None,
        known_location: str | None = None,
        known_duration: str | None = None,
        jurisdiction: str | None = None,
        taluka: str | None = None,
        clarification_count: int = 0,
        asked_fields: tuple[str, ...] = (),
        complaint_id: str | None = None,
        draft_ref: str | None = None,
        protected_identity_ref: str | None = None,
        include_historical_evidence: bool = True,
        request_id: str | None = None,
    ) -> AITriageResult:
        """Execute controlled LangGraph triage, invoke PolicyService, and record AI_SYSTEM audit."""
        cleaned_message = message.strip()
        if not cleaned_message:
            raise ValidationAppError(
                "Complaint message cannot be empty for triage.",
                code="empty_triage_message",
            )

        now = self._clock.now_utc()
        execution_id = uuid4()
        trace_id = f"trace-{execution_id.hex}"
        detected_hint, hint_uncertain = detect_language_heuristic(
            cleaned_message,
            fallback_hint=language_hint,
        )

        if not self._settings.is_ai_triage_active:
            disabled_result = AITriageResult(
                execution_id=execution_id,
                trace_id=trace_id,
                status=AIExecutionStatus.DISABLED,
                provider=self._provider.provider_name,
                model=self._provider.model_name,
                prompt_version=PROMPT_BUNDLE_VERSION,
                original_message=cleaned_message,
                detected_language=detected_hint,
                language_uncertain=hint_uncertain,
                clarification_count=clarification_count,
                recommended_next_step="manual_intake",
                fallback_to_manual=True,
                error_code="ai_triage_disabled",
                created_at=now,
            )
            await self._record_audit(
                result=disabled_result,
                actor_id=actor_id,
                complaint_id=complaint_id,
                draft_ref=draft_ref,
                reason="AI triage is disabled by configuration; routed safely to manual intake.",
                request_id=request_id,
            )
            return disabled_result

        categories = await self._load_active_categories()
        graph = build_triage_graph(
            provider=self._provider,
            policy_service=self._policy_service,
            settings=self._settings,
        )

        initial_state: TriageGraphState = {
            "execution_id": execution_id,
            "trace_id": trace_id,
            "original_message": cleaned_message,
            "language_hint": language_hint,
            "categories": categories,
            "prior_context": {
                "known_location": known_location,
                "known_duration": known_duration,
                "jurisdiction": jurisdiction,
                "taluka": taluka,
                "clarification_count": clarification_count,
                "asked_fields": asked_fields,
                "complaint_id": complaint_id,
                "actor_id": actor_id,
                "protected_identity_ref": protected_identity_ref,
                "request_id": request_id,
            },
            "retry_count": 0,
            "prompt_tokens": 0,
            "completion_tokens": 0,
            "total_tokens": 0,
            "traces": [],
            "fallback_to_manual": False,
            "policy_failed_closed": False,
        }

        final_state: dict[str, Any] = await graph.ainvoke(initial_state)

        usage = TokenUsage(
            prompt_tokens=int(final_state.get("prompt_tokens", 0)),
            completion_tokens=int(final_state.get("completion_tokens", 0)),
            total_tokens=int(final_state.get("total_tokens", 0)),
        )
        extraction = final_state.get("extraction")
        classification: CategoryClassificationSuggestion | None = final_state.get("classification")
        clarification = final_state.get("clarification")
        requires_clarification = bool(final_state.get("requires_clarification", False))
        policy_decision = final_state.get("policy_decision")
        fallback_to_manual = bool(final_state.get("fallback_to_manual", False))
        policy_failed_closed = bool(final_state.get("policy_failed_closed", False))
        error_code = final_state.get("provider_error_code")

        if policy_failed_closed:
            status = AIExecutionStatus.FAILED_CLOSED
            next_step = "policy_blocked"
        elif fallback_to_manual:
            status = AIExecutionStatus.FALLBACK_TO_MANUAL
            next_step = "manual_intake"
        elif requires_clarification and clarification is not None:
            status = AIExecutionStatus.NEEDS_CLARIFICATION
            next_step = "clarify"
        else:
            status = AIExecutionStatus.COMPLETED
            next_step = str(final_state.get("recommended_next_step", "citizen_review"))

        result = AITriageResult(
            execution_id=execution_id,
            trace_id=trace_id,
            status=status,
            provider=self._provider.provider_name,
            model=self._provider.model_name,
            prompt_version=PROMPT_BUNDLE_VERSION,
            original_message=cleaned_message,
            detected_language=final_state.get("detected_language", detected_hint),
            language_uncertain=bool(final_state.get("language_uncertain", hint_uncertain)),
            extraction=extraction,
            classification=classification,
            clarification=clarification,
            requires_clarification=requires_clarification,
            clarification_count=int(final_state.get("clarification_count", clarification_count)),
            policy_decision=policy_decision,
            recommended_next_step=next_step,
            fallback_to_manual=fallback_to_manual,
            error_code=str(error_code) if error_code is not None else None,
            retry_count=int(final_state.get("retry_count", 0)),
            token_usage=usage,
            traces=tuple(final_state.get("traces", ())),
            created_at=now,
        )

        if policy_failed_closed:
            human_reason = (
                f"Policy evaluation failed closed ({error_code or 'policy_engine_unavailable'})."
            )
        elif policy_decision is not None and policy_decision.decision_reasons:
            human_reason = policy_decision.decision_reasons[0]
        elif classification is not None and classification.requires_human_review_reason:
            human_reason = classification.requires_human_review_reason
        else:
            human_reason = "Structured AI triage execution recorded."
        await self._record_audit(
            result=result,
            actor_id=actor_id,
            complaint_id=complaint_id,
            draft_ref=draft_ref,
            reason=str(human_reason),
            request_id=request_id,
        )
        if policy_failed_closed:
            raise ServiceUnavailableError(
                "Authoritative policy engine unavailable during AI triage.",
                code="policy_engine_unavailable",
            )

        if (
            include_historical_evidence
            and self._historical_retrieval is not None
            and self._settings.historical_rag_enabled
            and status == AIExecutionStatus.COMPLETED
        ):
            is_sensitive_ctx = bool(
                (
                    policy_decision is not None
                    and (policy_decision.sensitive or policy_decision.identity_hiding_required)
                )
                or (extraction is not None and extraction.sensitive_content_detected)
            )
            loc_hint = known_location
            if loc_hint is None and extraction is not None:
                loc_hint = extraction.location.locality or extraction.location.landmark
            try:
                evidence_pkg = await self._historical_retrieval.retrieve_evidence(
                    query_text=cleaned_message,
                    actor_id=actor_id,
                    category_code=(
                        classification.category_code
                        if classification is not None
                        and classification.validated_against_master_data
                        else None
                    ),
                    subcategory_code=(
                        classification.subcategory_code
                        if classification is not None
                        and classification.validated_against_master_data
                        else None
                    ),
                    locality=loc_hint,
                    jurisdiction=jurisdiction,
                    taluka=taluka,
                    sensitive_mode=is_sensitive_ctx,
                    complaint_id=complaint_id,
                    request_id=request_id,
                )
                result = result.model_copy(update={"historical_evidence": evidence_pkg})
            except (EmbeddingProviderError, ServiceUnavailableError) as exc:
                _ai_service_logger.warning(
                    "Historical RAG context unavailable during triage; continuing without evidence",
                    extra={"context": {"error_code": exc.code, "execution_id": str(execution_id)}},
                )

        return result

    async def _record_audit(
        self,
        *,
        result: AITriageResult,
        actor_id: str,
        complaint_id: str | None,
        draft_ref: str | None,
        reason: str,
        request_id: str | None,
    ) -> None:
        classification = result.classification
        policy_decision = result.policy_decision
        conf = classification.confidence if classification is not None else None
        conf_source = (
            classification.confidence_source.value
            if classification is not None
            else ConfidenceSource.NONE.value
        )
        human_review_reason: str | None = None
        if policy_decision is not None and policy_decision.requires_human_review:
            human_review_reason = "; ".join(policy_decision.decision_reasons)
        elif classification is not None and classification.requires_human_review_reason:
            human_review_reason = classification.requires_human_review_reason

        metadata = {
            "execution_id": str(result.execution_id),
            "trace_id": result.trace_id,
            "draft_ref": mask_identifier(draft_ref) if draft_ref else None,
            "provider": result.provider,
            "model": result.model,
            "prompt_version": result.prompt_version,
            "input_language": result.detected_language.value,
            "suggested_category": (
                classification.category_code if classification is not None else None
            ),
            "confidence": conf,
            "confidence_source": conf_source,
            "policy_decision_id": (
                str(policy_decision.decision_id) if policy_decision is not None else None
            ),
            "token_usage": result.token_usage.model_dump(mode="json"),
            "success": result.status
            in {AIExecutionStatus.COMPLETED, AIExecutionStatus.NEEDS_CLARIFICATION},
            "status": result.status.value,
            "error_code": result.error_code,
            "retry_count": result.retry_count,
            "reason_for_human_review": human_review_reason,
            "requesting_actor": mask_identifier(actor_id),
        }

        await self._audit_sink.record(
            AuditEntry(
                complaint_id=complaint_id,
                actor_type=ActorType.AI_SYSTEM,
                actor_id=f"ai_system:{AI_TRIAGE_COMPONENT_ID}",
                action="ai_triage_executed",
                timestamp=result.created_at,
                component_id=AI_TRIAGE_COMPONENT_ID,
                reason=reason,
                confidence=conf,
                request_id=request_id,
                metadata=metadata,
            )
        )
        if self._tracer is not None:
            self._tracer.trace_event(
                "ai.triage.execution",
                attributes={
                    "execution_id": str(result.execution_id),
                    "trace_id": result.trace_id,
                    "status": result.status.value,
                    "provider": result.provider,
                    "model": result.model,
                    "retry_count": result.retry_count,
                    "policy_decision_id": metadata["policy_decision_id"],
                },
            )
        if self._observability is not None:
            try:
                exec_id = str(result.execution_id)
                now = result.created_at
                spans: list[TelemetryEventRecord] = []
                for idx, step in enumerate(result.traces):
                    node_name = step.node_name
                    comp_id = f"langgraph:{node_name}"
                    if node_name == "classify_category":
                        comp_type = "classifier"
                    elif node_name == "human_review_check":
                        comp_type = "human_checkpoint"
                    else:
                        comp_type = "langgraph_node"
                    is_llm_node = node_name in {"extract_grievance", "classify_category"}
                    spans.append(
                        TelemetryEventRecord(
                            execution_id=exec_id,
                            correlation_id=request_id or result.trace_id,
                            complaint_id=complaint_id,
                            span_id=f"{exec_id}:n{idx}",
                            component_id=comp_id,
                            component_type=comp_type,
                            event_type="workflow_node",
                            status=(
                                "failed" if step.status in _FAILED_STEP_STATUSES else "completed"
                            ),
                            provider_name=result.provider if is_llm_node else "langgraph",
                            model_name=result.model if is_llm_node else None,
                            latency_ms=step.duration_ms,
                            input_summary={"language": result.detected_language.value},
                            output_summary={"step_status": step.status, **step.metadata},
                            started_at=now,
                            completed_at=now,
                            created_at=now,
                        )
                    )
                tok = result.token_usage
                provider_status: SpanStatus = (
                    "failed" if result.status == AIExecutionStatus.FAILED_CLOSED else "completed"
                )
                spans.append(
                    TelemetryEventRecord(
                        execution_id=exec_id,
                        correlation_id=request_id or result.trace_id,
                        complaint_id=complaint_id,
                        span_id=f"{exec_id}:provider",
                        component_id="ai_provider",
                        component_type="llm_provider",
                        event_type="model_invocation",
                        status=provider_status,
                        provider_name=result.provider,
                        model_name=result.model,
                        prompt_tokens=tok.prompt_tokens if tok.total_tokens > 0 else None,
                        completion_tokens=tok.completion_tokens if tok.total_tokens > 0 else None,
                        total_tokens=tok.total_tokens if tok.total_tokens > 0 else None,
                        input_summary={"prompt_version": result.prompt_version},
                        output_summary={
                            "suggested_category": metadata["suggested_category"],
                            "confidence": conf,
                        },
                        error_code=result.error_code,
                        started_at=now,
                        completed_at=now,
                        created_at=now,
                    )
                )
                if policy_decision is not None:
                    spans.append(
                        TelemetryEventRecord(
                            execution_id=exec_id,
                            correlation_id=request_id or result.trace_id,
                            complaint_id=complaint_id,
                            span_id=f"{exec_id}:policy",
                            component_id="deterministic_policy_engine",
                            component_type="policy_engine",
                            event_type="policy_evaluated",
                            status="completed",
                            provider_name="internal",
                            model_name=policy_decision.policy_version,
                            output_summary={
                                "requires_human_review": policy_decision.requires_human_review,
                                "selected_department": (
                                    policy_decision.selected_department.department_code
                                    if policy_decision.selected_department is not None
                                    else None
                                ),
                                "reasons": list(policy_decision.decision_reasons),
                            },
                            started_at=now,
                            completed_at=now,
                            created_at=now,
                        )
                    )
                await self._observability.record_spans(spans)
            except Exception as exc:
                _ai_service_logger.warning(
                    "AI observability span persistence skipped safely",
                    extra={"context": {"error_type": type(exc).__name__}},
                )
        _ai_service_logger.info(
            "AI triage completed",
            extra={
                "context": {
                    "execution_id": str(result.execution_id),
                    "trace_id": result.trace_id,
                    "status": result.status.value,
                    "provider": result.provider,
                }
            },
        )
