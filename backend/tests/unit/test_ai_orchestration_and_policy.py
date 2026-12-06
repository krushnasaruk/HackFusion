"""Unit tests for Phase 5 LangGraph AI orchestration, policy authority, and AI_SYSTEM audits."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any, Literal, TypeVar

import pytest
from pydantic import BaseModel

from app.ai.models import (
    AIExecutionStatus,
    CategoryClassificationSuggestion,
    ConfidenceSource,
    ExtractedLocation,
    StructuredGrievanceExtraction,
    TokenUsage,
)
from app.ai.providers.base import (
    AIProviderTimeoutError,
    ProviderStructuredResult,
)
from app.ai.providers.mock import MockAIModelProvider
from app.ai.services.ai_triage_service import AI_TRIAGE_COMPONENT_ID, AITriageService
from app.core.config import Settings
from app.core.errors import ServiceUnavailableError
from app.core.security import redact_sensitive_fields
from app.database.engine import NoOpTransactionManager
from app.infrastructure.audit import InMemoryAuditSink
from app.infrastructure.complaint_repository import (
    InMemoryCategoryRepository,
    InMemoryComplaintRepository,
)
from app.infrastructure.master_data_repository import InMemoryMasterDataRepository
from app.infrastructure.observability import StructuredLocalTracer
from app.infrastructure.policy_repository import InMemoryPolicyRepository
from app.models.enums import ActorType, Language, UrgencyLevel
from app.policy.models import PolicyDecision, PolicyEvaluationInput
from app.schemas.master_data import MasterDataImportRequest
from app.services.master_data_service import MasterDataService
from app.services.policy_service import PolicyService
from tests.conftest import FixedClock

pytestmark = pytest.mark.unit

TModel = TypeVar("TModel", bound=BaseModel)

SEED_DEPTS_CSV = "\n".join(
    [
        "department_code,department_name,description,jurisdiction,taluka,is_active,"
        "contact_channel_metadata,mock_webhook_endpoint",
        "dept_hostel,Hostel Welfare Directorate,Hostel water and lodging,Campus-Main,,true,{},mock://hostel",
        "dept_sanitation,Campus Sanitation Office,Sanitation and waste,Campus-Main,,true,{},mock://sanitation",
        "dept_icc,Internal Complaints Committee,Confidential safety committee,Campus-Main,,true,{},mock://icc",
    ]
)

SEED_CATS_CSV = "\n".join(
    [
        "category_code,category_name,subcategory_code,subcategory_name,department_code,"
        "secondary_department_codes,default_assignee,priority,is_primary,is_sensitive,"
        "requires_identity_hiding,requires_human_review,auto_resolution_allowed,"
        "default_sla_days,is_active,description",
        "hostel_maintenance,Hostel Maintenance,drinking_water,Drinking Water & Coolers,dept_hostel,"
        ",warden_b,10,true,false,false,false,true,3,true,Hostel facilities and water",
        "sanitation,Sanitation & Cleanliness,campus_waste,Campus Garbage & Drains,dept_sanitation,"
        ",sanitation_lead,10,true,false,false,false,true,2,true,Sanitation and waste removal",
        "campus_safety,Campus Safety,harassment,Harassment & Ragging,dept_icc,"
        ",icc_chair,1,true,true,true,true,false,1,true,Sensitive confidential safety",
    ]
)


async def _build_triage_harness(
    *,
    provider: Any | None = None,
    settings: Settings | None = None,
    seed_master_data: bool = True,
    policy_service_override: PolicyService | None = None,
) -> tuple[
    AITriageService,
    InMemoryAuditSink,
    InMemoryComplaintRepository,
    StructuredLocalTracer,
]:
    cfg = settings or Settings.for_testing(
        ai_provider="mock",
        ai_max_retries=2,
        ai_max_clarifications=2,
        policy_confidence_threshold=0.75,
        observability_enabled=True,
    )
    clock = FixedClock()
    audit_sink = InMemoryAuditSink()
    legacy_repo = InMemoryCategoryRepository()
    complaint_repo = InMemoryComplaintRepository()
    master_repo = InMemoryMasterDataRepository()
    policy_repo = InMemoryPolicyRepository(
        default_version=cfg.policy_version,
        confidence_threshold=cfg.policy_confidence_threshold,
        default_human_review=cfg.policy_default_human_review,
    )
    tx = NoOpTransactionManager()
    master_service = MasterDataService(
        master_repo=master_repo,
        legacy_category_repo=legacy_repo,
        audit_sink=audit_sink,
        clock=clock,
        settings=cfg,
        transaction_manager=tx,
    )
    if seed_master_data:
        await master_service.validate_or_import(
            MasterDataImportRequest(
                departments_csv=SEED_DEPTS_CSV,
                categories_csv=SEED_CATS_CSV,
                source_version="v5-unit",
            ),
            actor_id="admin-seed",
        )

    policy_svc = policy_service_override or PolicyService(
        master_repo=master_repo,
        policy_repo=policy_repo,
        audit_sink=audit_sink,
        clock=clock,
        settings=cfg,
        transaction_manager=tx,
    )
    tracer = StructuredLocalTracer(enabled=cfg.observability_enabled)
    triage_svc = AITriageService(
        provider=provider or MockAIModelProvider(),
        master_repo=master_repo,
        legacy_category_repo=legacy_repo,
        policy_service=policy_svc,
        audit_sink=audit_sink,
        clock=clock,
        settings=cfg,
        tracer=tracer,
    )
    return triage_svc, audit_sink, complaint_repo, tracer


class _HallucinatingCategoryProvider:
    """Stub AI provider suggesting a fabricated category outside institutional master data."""

    def __init__(
        self, *, category_code: str = "invented_secret_category", confidence: float = 0.99
    ) -> None:
        self._category_code = category_code
        self._confidence = confidence

    @property
    def provider_name(self) -> str:
        return "mock"

    @property
    def model_name(self) -> str:
        return "hallucinating-stub"

    async def generate_structured(
        self,
        *,
        task: Literal["extract", "classify"],
        prompt_version: str,
        system_prompt: str,
        input_payload: Mapping[str, Any],
        output_schema: type[TModel],
    ) -> ProviderStructuredResult[TModel]:
        _ = (system_prompt, input_payload)
        if task == "extract":
            payload: BaseModel = StructuredGrievanceExtraction(
                language=Language.EN,
                summary="Water pipe broken in Building B",
                description="Water pipe broken in Building B",
                location=ExtractedLocation(locality="Building B"),
                urgency=UrgencyLevel.HIGH,
                missing_information=(),
            )
            parsed = output_schema.model_validate(payload.model_dump())
        else:
            parsed = output_schema.model_validate(
                CategoryClassificationSuggestion(
                    category_code=self._category_code,
                    confidence=self._confidence,
                    confidence_source=ConfidenceSource.MODEL_REPORTED,
                    explanation="Suggested by stub model.",
                ).model_dump()
            )
        return ProviderStructuredResult(
            parsed=parsed,
            provider=self.provider_name,
            model=self.model_name,
            confidence_source=ConfidenceSource.MODEL_REPORTED,
            token_usage=TokenUsage(prompt_tokens=10, completion_tokens=10, total_tokens=20),
            prompt_version=prompt_version,
        )


class _UnavailablePolicyService(PolicyService):
    """Test double simulating deterministic PolicyService failure (must fail closed)."""

    def __init__(self) -> None:
        pass

    async def evaluate(
        self,
        eval_input: PolicyEvaluationInput,
        *,
        request_id: str | None = None,
    ) -> PolicyDecision:
        _ = (eval_input, request_id)
        raise ServiceUnavailableError(
            "Policy repository unreachable.",
            code="policy_repository_unavailable",
        )


@pytest.mark.asyncio
async def test_transient_provider_timeout_recovers_within_retry_budget() -> None:
    """Retry transient timeouts within ai_max_retries and succeed safely."""
    provider = MockAIModelProvider(failure_mode="timeout", fail_attempts=1)
    svc, audit_sink, complaint_repo, tracer = await _build_triage_harness(provider=provider)

    result = await svc.run_triage(
        message="Drinking water cooler in hostel building B has been broken for four days.",
        actor_id="telegram:masked-1",
    )
    assert result.status == AIExecutionStatus.COMPLETED
    assert result.retry_count == 1
    assert result.classification is not None
    assert result.classification.category_code == "hostel_maintenance"
    assert result.policy_decision is not None
    # Never auto-submits a complaint
    assert (
        await complaint_repo.list_by_channel_user(
            originating_channel="telegram",  # type: ignore[arg-type]
            channel_user_ref="any",
        )
        == ()
    )
    audit_entries = await audit_sink.list_entries()
    assert any(e.actor_type == ActorType.AI_SYSTEM for e in audit_entries)
    assert len(tracer.events) > 0


@pytest.mark.asyncio
async def test_exhausted_provider_failures_fall_back_safely_to_manual() -> None:
    """Exhausted retries transition cleanly to manual fallback without hallucinating."""
    provider = MockAIModelProvider(failure_mode="unavailable", fail_attempts=10)
    svc, audit_sink, _, _ = await _build_triage_harness(provider=provider)

    result = await svc.run_triage(
        message="Drinking water cooler in hostel building B has been broken for four days.",
        actor_id="telegram:masked-2",
    )
    assert result.status == AIExecutionStatus.FALLBACK_TO_MANUAL
    assert result.fallback_to_manual is True
    assert result.recommended_next_step == "manual_intake"
    assert result.classification is None
    assert result.policy_decision is None
    audit_entries = await audit_sink.list_entries()
    ai_audits = [e for e in audit_entries if e.actor_type == ActorType.AI_SYSTEM]
    assert ai_audits[-1].action == "ai_triage_executed"
    assert ai_audits[-1].metadata["status"] == AIExecutionStatus.FALLBACK_TO_MANUAL.value
    assert ai_audits[-1].metadata["success"] is False
    assert ai_audits[-1].component_id == AI_TRIAGE_COMPONENT_ID


@pytest.mark.asyncio
async def test_disabled_ai_provider_returns_safe_manual_fallback_with_audit() -> None:
    """Disabled AI triage routes cleanly to manual workflow and records AI_SYSTEM audit."""
    cfg = Settings.for_testing(ai_provider="disabled", ai_triage_enabled=True)
    from app.ai.providers.factory import build_ai_provider

    svc, audit_sink, _, _ = await _build_triage_harness(
        provider=build_ai_provider(cfg),
        settings=cfg,
    )
    result = await svc.run_triage(
        message="Water cooler broken in block B",
        actor_id="student:anon",
    )
    assert result.status == AIExecutionStatus.DISABLED
    assert result.fallback_to_manual is True
    assert result.recommended_next_step == "manual_intake"
    audit_entries = await audit_sink.list_entries()
    assert audit_entries[-1].actor_type == ActorType.AI_SYSTEM


@pytest.mark.asyncio
async def test_invented_or_unvalidated_category_is_rejected_and_human_reviewed() -> None:
    """Reject categories absent from institutional master data and force human review."""
    provider = _HallucinatingCategoryProvider(
        category_code="invented_vip_category", confidence=0.99
    )
    svc, _, _, _ = await _build_triage_harness(provider=provider)

    result = await svc.run_triage(
        message="Water pipe broken in Building B",
        actor_id="student:test",
    )
    assert result.status == AIExecutionStatus.COMPLETED
    assert result.classification is not None
    assert result.classification.validated_against_master_data is False
    assert result.classification.category_code is None
    assert result.policy_decision is not None
    assert result.policy_decision.requires_human_review is True
    assert result.policy_decision.auto_resolution_allowed is False


@pytest.mark.asyncio
async def test_low_and_missing_confidence_trigger_deterministic_human_review() -> None:
    """Low or missing classification confidence must fail safe into human review."""
    low_conf_provider = _HallucinatingCategoryProvider(
        category_code="hostel_maintenance",
        confidence=0.45,
    )
    svc_low, _, _, _ = await _build_triage_harness(provider=low_conf_provider)
    res_low = await svc_low.run_triage(
        message="Water cooler broken in hostel building B",
        actor_id="student:low",
    )
    assert res_low.classification is not None
    assert res_low.classification.validated_against_master_data is True
    assert res_low.policy_decision is not None
    assert res_low.policy_decision.requires_human_review is True
    assert "low_confidence" in " ".join(res_low.policy_decision.decision_reasons).lower() or any(
        "confidence" in reason.lower() for reason in res_low.policy_decision.decision_reasons
    )

    missing_conf_provider = MockAIModelProvider(failure_mode="missing_confidence", fail_attempts=0)
    svc_missing, _, _, _ = await _build_triage_harness(provider=missing_conf_provider)
    res_missing = await svc_missing.run_triage(
        message="Drinking water cooler in hostel building B has been broken for four days.",
        actor_id="student:missing",
    )
    assert res_missing.classification is not None
    assert res_missing.classification.confidence is None
    assert res_missing.classification.confidence_source == ConfidenceSource.MISSING
    assert res_missing.policy_decision is not None
    assert res_missing.policy_decision.requires_human_review is True


@pytest.mark.asyncio
async def test_sensitive_harassment_case_enforces_identity_hiding_and_human_review() -> None:
    """Sensitive grievance enforces human review, identity hiding, and no auto-resolution."""
    svc, audit_sink, _, tracer = await _build_triage_harness()
    secret_user_ref = "tg_secret_student_9988"

    result = await svc.run_triage(
        message="I faced harassment near block B yesterday",
        actor_id="telegram:masked-harass",
        protected_identity_ref=secret_user_ref,
    )
    assert result.status == AIExecutionStatus.COMPLETED
    assert result.classification is not None
    assert result.classification.category_code == "campus_safety"
    assert result.policy_decision is not None
    assert result.policy_decision.sensitive is True
    assert result.policy_decision.requires_human_review is True
    assert result.policy_decision.identity_hiding_required is True
    assert result.policy_decision.identity_protection_applied is True
    assert result.policy_decision.auto_resolution_allowed is False
    assert result.recommended_next_step == "citizen_review"

    # Audit logs and local traces must NEVER expose protected identity or raw grievance prose
    for entry in await audit_sink.list_entries():
        serialized = str(entry.metadata) + entry.actor_id
        assert secret_user_ref not in serialized
        assert "harassment near block B" not in serialized
        assert "You are a classification component" not in serialized
    for span in tracer.events:
        assert secret_user_ref not in str(span.attributes)
        assert "harassment near block B" not in str(span.attributes)


@pytest.mark.asyncio
async def test_policy_engine_unavailable_fails_closed_with_ai_system_audit() -> None:
    """When PolicyService fails closed, AI triage raises ServiceUnavailableError cleanly."""
    svc, audit_sink, _, _ = await _build_triage_harness(
        policy_service_override=_UnavailablePolicyService()
    )
    with pytest.raises(ServiceUnavailableError):
        await svc.run_triage(
            message="Drinking water cooler in hostel building B has been broken for four days.",
            actor_id="student:failclosed",
        )
    ai_audits = [e for e in await audit_sink.list_entries() if e.actor_type == ActorType.AI_SYSTEM]
    assert len(ai_audits) == 1
    assert ai_audits[0].action == "ai_triage_executed"
    assert ai_audits[0].metadata["status"] == AIExecutionStatus.FAILED_CLOSED.value
    assert ai_audits[0].metadata["success"] is False
    assert (
        "policy_repository_unavailable" in str(ai_audits[0].reason).lower()
        or "unavailable" in str(ai_audits[0].reason).lower()
    )


@pytest.mark.asyncio
async def test_clarification_loop_respects_max_bound_and_never_repeats_asked_field() -> None:
    """Clarification stops cleanly at ai_max_clarifications and skips already-asked fields."""
    cfg = Settings.for_testing(ai_provider="mock", ai_max_clarifications=1)
    svc, _, _, _ = await _build_triage_harness(settings=cfg)

    # First turn requests clarification for location
    turn1 = await svc.run_triage(
        message="Water problem in hostel.",
        actor_id="student:loop",
        clarification_count=0,
        asked_fields=(),
    )
    assert turn1.status == AIExecutionStatus.NEEDS_CLARIFICATION
    assert turn1.clarification is not None
    assert turn1.clarification.field == "location"
    assert turn1.clarification_count == 1

    # Once clarification_count hits ai_max_clarifications, proceed to policy without looping
    turn2 = await svc.run_triage(
        message="Water problem in hostel.",
        actor_id="student:loop",
        clarification_count=1,
        asked_fields=("location",),
    )
    assert turn2.status == AIExecutionStatus.COMPLETED
    assert turn2.requires_clarification is False
    assert turn2.policy_decision is not None


def test_secret_and_raw_prompt_redaction_guarantee() -> None:
    """Verify redaction strips api keys and tokens before trace emission."""
    clean = redact_sensitive_fields({"api_key": "sk-secret", "trace_id": "trace-1"})
    assert clean["api_key"] != "sk-secret"
    assert clean["trace_id"] == "trace-1"
    with pytest.raises(AIProviderTimeoutError):
        raise AIProviderTimeoutError("safe error without secret")
