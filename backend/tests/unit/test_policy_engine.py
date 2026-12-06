"""Unit tests verifying deterministic policy rules, versioning, and audit provenance."""

from __future__ import annotations

import pytest

from app.core.config import Settings
from app.infrastructure.audit import InMemoryAuditSink
from app.infrastructure.complaint_repository import InMemoryCategoryRepository
from app.infrastructure.master_data_repository import InMemoryMasterDataRepository
from app.infrastructure.policy_repository import InMemoryPolicyRepository
from app.models.enums import ActorType, Role
from app.policy.models import (
    DETERMINISTIC_POLICY_COMPONENT_ID,
    PolicyAction,
    PolicyEvaluationInput,
    apply_identity_hiding_policy,
)
from app.schemas.master_data import MasterDataImportRequest
from app.services.master_data_service import MasterDataService
from app.services.policy_service import PolicyService
from tests.conftest import FixedClock

pytestmark = pytest.mark.unit

POLICY_DEPTS_CSV = "\n".join(
    [
        "department_code,department_name,description,jurisdiction,taluka,is_active,"
        "contact_channel_metadata,mock_webhook_endpoint",
        "dept_hostel,Hostel Welfare Directorate,Synthetic hostel maintenance,District-North,"
        "Taluka-A,true,{},mock://webhooks/hostel",
        "dept_welfare,Student Welfare Backup,Synthetic backup office,District-North,"
        ",true,{},mock://webhooks/welfare",
        "dept_icc,Internal Complaints Committee,Synthetic confidential committee,District-North,"
        ",true,{},mock://webhooks/icc",
    ]
)

POLICY_CATS_CSV = "\n".join(
    [
        "category_code,category_name,subcategory_code,subcategory_name,department_code,"
        "secondary_department_codes,default_assignee,priority,is_primary,is_sensitive,"
        "requires_identity_hiding,requires_human_review,auto_resolution_allowed,"
        "default_sla_days,is_active,description",
        "routine_facility,Routine Facility,drinking_water,Drinking Water,dept_hostel,"
        "dept_welfare,warden_a,10,true,false,false,false,true,3,true,Synthetic routine",
        "general_inquiry,General Inquiry,timetable,Timetable Help,dept_welfare,"
        ",dean_office,10,true,false,false,true,false,5,true,Synthetic human-reviewed routine",
        "campus_safety,Campus Safety,harassment,Harassment Report,dept_icc,"
        ",icc_chair,1,true,true,true,true,false,2,true,Synthetic sensitive category",
        "unmapped_only,Unmapped Test,sub_none,No Dept,,,,,,,,",
    ]
)[:-41]  # Keep header + first 3 valid categories cleanly


async def _setup_policy_harness() -> tuple[
    PolicyService,
    InMemoryMasterDataRepository,
    InMemoryPolicyRepository,
    InMemoryAuditSink,
]:
    settings = Settings.for_testing(policy_confidence_threshold=0.75)
    clock = FixedClock()
    master_repo = InMemoryMasterDataRepository()
    policy_repo = InMemoryPolicyRepository(
        default_version=settings.policy_version,
        confidence_threshold=settings.policy_confidence_threshold,
        default_human_review=settings.policy_default_human_review,
    )
    audit_sink = InMemoryAuditSink()
    master_svc = MasterDataService(
        master_repo=master_repo,
        legacy_category_repo=InMemoryCategoryRepository(),
        audit_sink=audit_sink,
        clock=clock,
        settings=settings,
    )
    await master_svc.validate_or_import(
        MasterDataImportRequest(
            departments_csv=POLICY_DEPTS_CSV,
            categories_csv="\n".join(POLICY_CATS_CSV.splitlines()[:4]),
            source_version="synthetic-policy-v1",
        ),
        actor_id="admin-seed",
    )
    policy_svc = PolicyService(
        master_repo=master_repo,
        policy_repo=policy_repo,
        audit_sink=audit_sink,
        clock=clock,
        settings=settings,
    )
    return policy_svc, master_repo, policy_repo, audit_sink


async def test_policy_all_deterministic_rules_and_invariants() -> None:
    policy_svc, master_repo, policy_repo, audit_sink = await _setup_policy_harness()

    # 1. Normal category with human review required & deterministic primary selection
    d_normal = await policy_svc.evaluate(
        PolicyEvaluationInput(
            complaint_id="HF-2026-23456789",
            category_code="general_inquiry",
            subcategory_code="timetable",
            jurisdiction="District-North",
            classification_confidence=0.90,
            requested_by_actor_id="officer-1",
            requested_by_actor_type=ActorType.USER,
        )
    )
    assert d_normal.selected_department is not None
    assert d_normal.selected_department.department_code == "dept_welfare"
    assert d_normal.requires_human_review is True
    assert d_normal.auto_resolution_allowed is False
    assert PolicyAction.AUTO_REJECT_COMPLAINT in d_normal.blocked_actions

    # 2, 3, 4, 5. Sensitive & identity-hiding category cannot auto-close or auto-reject
    d_sensitive = await policy_svc.evaluate(
        PolicyEvaluationInput(
            complaint_id="HF-2026-3456789A",
            category_code="campus_safety",
            subcategory_code="harassment",
            jurisdiction="District-North",
            classification_confidence=0.99,
            requested_by_actor_id="stu-sensitive-9988",
            requested_by_actor_type=ActorType.USER,
            protected_identity_ref="stu-sensitive-9988",
        )
    )
    assert d_sensitive.sensitive is True
    assert d_sensitive.requires_human_review is True
    assert d_sensitive.auto_resolution_allowed is False
    assert d_sensitive.identity_hiding_required is True
    assert d_sensitive.identity_protection_applied is True
    assert d_sensitive.protected_identity_preview == "****************88"
    assert PolicyAction.MASK_IDENTITY in d_sensitive.permitted_actions
    assert PolicyAction.AUTO_CLOSE_COMPLAINT in d_sensitive.blocked_actions
    assert PolicyAction.AUTO_REJECT_COMPLAINT in d_sensitive.blocked_actions
    assert PolicyAction.ALLOW_AUTO_RESOLUTION not in d_sensitive.permitted_actions
    assert "9988" not in (
        apply_identity_hiding_policy(
            "stu-9988",
            identity_hiding_required=True,
            caller_role=Role.OFFICER,
        )
        or ""
    )

    # 6. Unknown category fails closed to human review without guessing department
    d_unknown = await policy_svc.evaluate(
        PolicyEvaluationInput(
            category_code="invented_category",
            jurisdiction="District-North",
            classification_confidence=0.99,
        )
    )
    assert d_unknown.requires_human_review is True
    assert d_unknown.auto_resolution_allowed is False
    assert d_unknown.selected_department is None
    assert any("category_missing_or_unknown" in r for r in d_unknown.decision_reasons)

    # 7. Valid category missing active department mapping fails safely
    from datetime import UTC, datetime
    from uuid import uuid4

    from app.models.master_data import GrievanceCategoryRecord

    now = datetime(2026, 12, 3, 12, 0, 0, tzinfo=UTC)
    await master_repo.apply_import_batch(
        departments=(),
        categories=(
            GrievanceCategoryRecord(
                id=uuid4(),
                category_code="no_dept_cat",
                category_name="No Dept Category",
                is_sensitive=False,
                requires_identity_hiding=False,
                requires_human_review=False,
                auto_resolution_allowed=True,
                default_sla_days=4,
                is_active=True,
                source_version="test",
                created_at=now,
                updated_at=now,
            ),
        ),
        mappings=(),
        update_strategy="preserve_existing",
        now=now,
    )
    d_no_map = await policy_svc.evaluate(
        PolicyEvaluationInput(category_code="no_dept_cat", classification_confidence=0.95)
    )
    assert d_no_map.selected_department is None
    assert d_no_map.requires_human_review is True
    assert any("no_department_mapping" in r for r in d_no_map.decision_reasons)

    # 8. Invalid jurisdiction prevents automatic routing
    d_bad_jur = await policy_svc.evaluate(
        PolicyEvaluationInput(
            category_code="routine_facility",
            subcategory_code="drinking_water",
            jurisdiction="District-Unknown",
            classification_confidence=0.99,
        )
    )
    assert d_bad_jur.selected_department is None
    assert d_bad_jur.department_candidates == ()
    assert d_bad_jur.requires_human_review is True
    assert PolicyAction.AUTO_ROUTE_DEPARTMENT in d_bad_jur.blocked_actions

    # 9. Low confidence requires human review
    d_low_conf = await policy_svc.evaluate(
        PolicyEvaluationInput(
            category_code="routine_facility",
            subcategory_code="drinking_water",
            jurisdiction="District-North",
            taluka="Taluka-A",
            classification_confidence=0.40,
        )
    )
    assert d_low_conf.requires_human_review is True
    assert d_low_conf.auto_resolution_allowed is False
    assert any("confidence_below_threshold" in r for r in d_low_conf.decision_reasons)

    # 10. Missing confidence never counts as high confidence
    d_no_conf = await policy_svc.evaluate(
        PolicyEvaluationInput(
            category_code="routine_facility",
            subcategory_code="drinking_water",
            jurisdiction="District-North",
            taluka="Taluka-A",
            classification_confidence=None,
        )
    )
    assert d_no_conf.requires_human_review is True
    assert d_no_conf.auto_resolution_allowed is False
    assert any("confidence_missing" in r for r in d_no_conf.decision_reasons)

    # 11 & 13. Valid high-confidence routine category selects primary dept deterministically
    d_routine_a = await policy_svc.evaluate(
        PolicyEvaluationInput(
            category_code="routine_facility",
            subcategory_code="drinking_water",
            jurisdiction="District-North",
            taluka="Taluka-A",
            classification_confidence=0.92,
            requested_by_actor_id="agent:triage_v1",
            requested_by_actor_type=ActorType.AI_SYSTEM,
            requested_by_component_id="future_triage_agent",
        )
    )
    d_routine_b = await policy_svc.evaluate(
        PolicyEvaluationInput(
            category_code="routine_facility",
            subcategory_code="drinking_water",
            jurisdiction="District-North",
            taluka="Taluka-A",
            classification_confidence=0.92,
            requested_by_actor_id="agent:triage_v1",
            requested_by_actor_type=ActorType.AI_SYSTEM,
            requested_by_component_id="future_triage_agent",
        )
    )
    assert d_routine_a.requires_human_review is False
    assert d_routine_a.auto_resolution_allowed is True
    assert d_routine_a.selected_department is not None
    assert d_routine_a.selected_department.department_code == "dept_hostel"
    assert [c.department_code for c in d_routine_a.department_candidates] == [
        "dept_hostel",
        "dept_welfare",
    ]
    assert d_routine_a.decision_reasons == d_routine_b.decision_reasons
    assert PolicyAction.AUTO_REJECT_COMPLAINT in d_routine_a.blocked_actions

    # 12 & 14. Policy changes do not rewrite historical decisions
    await policy_svc.create_version(
        version="2026.2.0",
        confidence_threshold=0.98,
        default_human_review=True,
        activate=True,
        created_by="admin-1",
    )
    d_after_update = await policy_svc.evaluate(
        PolicyEvaluationInput(
            category_code="routine_facility",
            subcategory_code="drinking_water",
            jurisdiction="District-North",
            taluka="Taluka-A",
            classification_confidence=0.92,
        )
    )
    assert d_after_update.policy_version == "2026.2.0"
    assert d_after_update.confidence_threshold == 0.98
    assert d_after_update.requires_human_review is True

    reloaded_historical = await policy_repo.get_decision(d_routine_a.decision_id)
    assert reloaded_historical is not None
    assert reloaded_historical.policy_version == "2026.1.0"
    assert reloaded_historical.confidence_threshold == 0.75
    assert reloaded_historical.requires_human_review is False

    # Audit entries capture SYSTEM engine actor + separate requesting AI component identity.
    policy_audits = [e for e in await audit_sink.list_entries() if e.action == "policy_evaluated"]
    assert len(policy_audits) >= 7
    ai_req_audit = [
        e
        for e in policy_audits
        if e.metadata.get("requested_by_component_id") == "future_triage_agent"
    ][-1]
    assert ai_req_audit.actor_type == ActorType.SYSTEM
    assert ai_req_audit.component_id == DETERMINISTIC_POLICY_COMPONENT_ID
    assert ai_req_audit.metadata["requested_by_actor_type"] == "ai_system"
    assert ai_req_audit.metadata["policy_version"] == "2026.1.0"
    assert "description" not in ai_req_audit.metadata


def test_policy_decision_model_and_settings_reject_permissive_overrides() -> None:
    """Verify Pydantic safety invariants block invalid settings and forbidden actions."""
    from datetime import UTC, datetime
    from uuid import uuid4

    from pydantic import ValidationError

    from app.models.enums import Environment
    from app.policy.models import PolicyDecision

    now = datetime(2026, 12, 3, 12, 0, 0, tzinfo=UTC)
    with pytest.raises(ValidationError, match="AUTO_REJECT_COMPLAINT"):
        PolicyDecision(
            decision_id=uuid4(),
            policy_version="2026.1.0",
            confidence_threshold=0.75,
            requires_human_review=True,
            identity_hiding_required=False,
            sensitive=False,
            auto_resolution_allowed=False,
            permitted_actions=(PolicyAction.AUTO_REJECT_COMPLAINT,),
            blocked_actions=(),
            decision_reasons=("invalid",),
            requested_by_actor_id="caller",
            requested_by_actor_type=ActorType.SYSTEM,
            created_at=now,
        )

    with pytest.raises(ValidationError, match="Sensitive decisions must require human review"):
        PolicyDecision(
            decision_id=uuid4(),
            policy_version="2026.1.0",
            confidence_threshold=0.75,
            requires_human_review=False,
            identity_hiding_required=True,
            sensitive=True,
            auto_resolution_allowed=False,
            permitted_actions=(PolicyAction.MASK_IDENTITY,),
            blocked_actions=(PolicyAction.AUTO_REJECT_COMPLAINT,),
            decision_reasons=("invalid",),
            requested_by_actor_id="caller",
            requested_by_actor_type=ActorType.SYSTEM,
            created_at=now,
        )

    with pytest.raises(ValidationError, match="policy_confidence_threshold"):
        Settings.for_testing(policy_confidence_threshold=0.0)

    with pytest.raises(ValidationError, match="POLICY_DEFAULT_HUMAN_REVIEW"):
        Settings(
            _env_file=None,
            environment=Environment.PRODUCTION,
            debug=False,
            policy_default_human_review=False,
            cors_allowed_origins=["https://portal.example.edu"],
        )
