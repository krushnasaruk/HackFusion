"""Unit tests for Phase 7 SLA predictions, Scenarios A-D, escalation, and safety rules."""

from __future__ import annotations

import csv
from datetime import UTC, datetime, timedelta
from pathlib import Path
from uuid import uuid4

import pytest

from app.core.config import Settings
from app.core.errors import AuthorizationError, ConflictError
from app.embeddings.models import compute_content_hash
from app.infrastructure.audit import InMemoryAuditSink
from app.infrastructure.complaint_repository import (
    InMemoryCategoryRepository,
    InMemoryComplaintRepository,
)
from app.infrastructure.historical_repository import InMemoryHistoricalRepository
from app.infrastructure.master_data_repository import InMemoryMasterDataRepository
from app.infrastructure.observability import StructuredLocalTracer
from app.infrastructure.policy_repository import InMemoryPolicyRepository
from app.infrastructure.prediction_repository import InMemoryPredictionRepository
from app.models.complaint import ComplaintRecord
from app.models.enums import (
    ActorType,
    Channel,
    ComplaintStatus,
    Language,
    Role,
    UrgencyLevel,
)
from app.models.historical import (
    HistoricalCaseRecord,
    IncidentComplaintLink,
    IncidentRecord,
    IncidentRelationshipType,
    ResolutionStatus,
)
from app.models.ids import COMPLAINT_ID_ALPHABET
from app.models.prediction import (
    PredictionStatus,
    ProactiveRecommendationRecord,
    RecommendationStatus,
    RecommendationTargetType,
    RecommendationType,
    RiskLevel,
)
from app.policy.models import PolicyEvaluationInput
from app.prediction.services.prioritization_service import PrioritizationService
from app.prediction.services.recurrence_prediction_service import RecurrencePredictionService
from app.prediction.services.sla_prediction_service import SLAPredictionService
from app.prediction.training.pipeline import train_and_evaluate_sla_models
from app.schemas.master_data import MasterDataImportRequest
from app.services.master_data_service import MasterDataService
from app.services.policy_service import PolicyService
from tests.conftest import FixedClock

REPO_ROOT = Path(__file__).resolve().parents[3]
HIST_CSV = REPO_ROOT / "datasets" / "mock_grievance_history.csv"
SUPP_CSV = REPO_ROOT / "datasets" / "mock_sla_training_supplement.csv"


def _load_all_synthetic_history() -> list[HistoricalCaseRecord]:
    now = datetime(2026, 10, 1, 0, 0, tzinfo=UTC)
    out: list[HistoricalCaseRecord] = []
    for path in (HIST_CSV, SUPP_CSV):
        if not path.exists():
            continue
        with path.open("r", encoding="utf-8", newline="") as handle:
            for row in csv.DictReader(handle):
                rep = datetime.fromisoformat(row["reported_at"].replace("Z", "+00:00"))
                res_raw = (row.get("resolved_at") or "").strip()
                res = datetime.fromisoformat(res_raw.replace("Z", "+00:00")) if res_raw else None
                desc = row["description"].strip()
                cat = row["category_code"].strip().lower()
                out.append(
                    HistoricalCaseRecord(
                        id=uuid4(),
                        historical_case_id=row["historical_case_id"].strip(),
                        category_code=cat,
                        subcategory_code=(row.get("subcategory_code") or "").strip() or None,
                        description=desc,
                        summary=row["summary"].strip(),
                        locality=(row.get("locality") or "").strip() or None,
                        landmark=(row.get("landmark") or "").strip() or None,
                        jurisdiction=row["jurisdiction"].strip(),
                        taluka=(row.get("taluka") or "").strip() or None,
                        reported_at=rep,
                        resolved_at=res,
                        resolution_status=ResolutionStatus(
                            row["resolution_status"].strip().lower()
                        ),
                        resolution_summary=(row.get("resolution_summary") or "").strip() or None,
                        department_code=(row.get("department_code") or "").strip() or None,
                        is_sensitive=(cat == "synthetic_campus_safety"),
                        source_type=row["source_type"].strip(),
                        is_synthetic=True,
                        source_version="unit-bench",
                        raw_record={},
                        content_hash=compute_content_hash(desc),
                        created_at=now,
                        updated_at=now,
                    )
                )
    return out


async def _build_phase7_harness(
    *,
    now: datetime | None = None,
    with_history: bool = True,
) -> tuple[
    SLAPredictionService,
    RecurrencePredictionService,
    PrioritizationService,
    PolicyService,
    InMemoryComplaintRepository,
    InMemoryHistoricalRepository,
    InMemoryAuditSink,
    FixedClock,
]:
    clock = FixedClock(now or datetime(2026, 10, 20, 12, 0, tzinfo=UTC))
    settings = Settings.for_testing(
        prediction_min_historical_samples=5,
        prediction_min_department_samples=5,
        prediction_department_backlog_alert_count=5,
        prediction_incident_spike_threshold=3,
        observability_enabled=True,
    )
    audit = InMemoryAuditSink()
    comp_repo = InMemoryComplaintRepository()
    master_repo = InMemoryMasterDataRepository()
    policy_repo = InMemoryPolicyRepository()
    hist_repo = InMemoryHistoricalRepository(complaint_repository=comp_repo)
    pred_repo = InMemoryPredictionRepository(
        complaint_repository=comp_repo,
        historical_repository=hist_repo,
        policy_repository=policy_repo,
    )
    tracer = StructuredLocalTracer(enabled=True)

    # Seed master data with water, sensitive campus safety, and a sparse new department.
    dept_csv = (
        "department_code,department_name,jurisdiction,taluka,is_active\n"
        "SYNTH_DEPT_WATER,Synthetic Water Engineering,Synthetic Campus Zone,Taluka Alpha,true\n"
        "SYNTH_DEPT_SAFETY,Synthetic Campus Safety Cell,Synthetic Campus Zone,Taluka Alpha,true\n"
        "DEPT_SPARSE_NEW,Newly Formed Green Initiative,Synthetic Campus Zone,Taluka Alpha,true\n"
    )
    cat_csv = (
        "category_code,category_name,subcategory_code,subcategory_name,description,"
        "is_sensitive,requires_identity_hiding,requires_human_review,auto_resolution_allowed,"
        "default_sla_days,department_code,is_active\n"
        "synthetic_water_supply,Water Supply,,,Pipelines and coolers,false,false,false,false,5,"
        "SYNTH_DEPT_WATER,true\n"
        "synthetic_campus_safety,Campus Safety,,,Confidential safety reports,true,true,true,false,"
        "3,SYNTH_DEPT_SAFETY,true\n"
        "synthetic_new_green,Green Solar,,,New experimental initiative,false,false,false,false,7,"
        "DEPT_SPARSE_NEW,true\n"
    )
    master_svc = MasterDataService(
        master_repo=master_repo,
        legacy_category_repo=InMemoryCategoryRepository(),
        audit_sink=audit,
        clock=clock,
        settings=settings,
    )
    imp_res = await master_svc.validate_or_import(
        MasterDataImportRequest(
            departments_csv=dept_csv,
            categories_csv=cat_csv,
            source_version="p7-unit-md",
        ),
        actor_id="adm-unit",
    )
    assert imp_res.valid is True

    if with_history:
        cases = _load_all_synthetic_history()
        await hist_repo.apply_historical_cases(cases, strategy="overwrite", now=clock.now_utc())
        train_res = train_and_evaluate_sla_models(
            cases,
            model_version="sla-unit-1.0.0",
            training_dataset_version="unit_combined",
            now=clock.now_utc(),
        )
    else:
        cases = []
        train_res = None

    policy_svc = PolicyService(
        master_repo=master_repo,
        policy_repo=policy_repo,
        audit_sink=audit,
        clock=clock,
        settings=settings,
    )
    sla_svc = SLAPredictionService(
        prediction_repo=pred_repo,
        complaint_repo=comp_repo,
        audit_sink=audit,
        clock=clock,
        settings=settings,
        master_repo=master_repo,
        tracer=tracer,
    )
    if train_res is not None:
        sla_svc.registry.set_in_memory_bundle(train_res.bundle)
        await pred_repo.save_model_run(train_res.model_run, activate=True)

    rec_svc = RecurrencePredictionService(
        prediction_repo=pred_repo,
        historical_repo=hist_repo,
        clock=clock,
        settings=settings,
        master_repo=master_repo,
    )
    prio_svc = PrioritizationService(
        prediction_repo=pred_repo,
        historical_repo=hist_repo,
        sla_service=sla_svc,
        recurrence_service=rec_svc,
        audit_sink=audit,
        clock=clock,
        settings=settings,
    )
    return sla_svc, rec_svc, prio_svc, policy_svc, comp_repo, hist_repo, audit, clock


def _make_complaint(
    cid: str,
    cat: str,
    loc: str,
    created_at: datetime,
    *,
    urgency: UrgencyLevel = UrgencyLevel.NORMAL,
    status: ComplaintStatus = ComplaintStatus.AWAITING_REVIEW,
) -> ComplaintRecord:
    return ComplaintRecord(
        complaint_id=cid,
        originating_channel=Channel.TELEGRAM,
        channel_user_ref="tg:stu-unit-9",
        channel_identity_verified=False,
        language=Language.EN,
        category_code=cat,
        category_label=cat,
        description=f"Detailed citizen grievance about {cat} in {loc}.",
        location=loc,
        urgency=urgency,
        status=status,
        confirmed_by_submitter=True,
        created_at=created_at,
        updated_at=created_at,
    )


@pytest.mark.asyncio
async def test_phase7_scenarios_a_b_c_d_and_safety_rules() -> None:
    """Verify Scenarios A, B, C, D plus overdue distinction and human escalation governance."""
    (
        sla_svc,
        rec_svc,
        prio_svc,
        policy_svc,
        comp_repo,
        hist_repo,
        audit,
        clock,
    ) = await _build_phase7_harness()
    now = clock.now_utc()

    # Scenario A: Water complaint with heavy active queue + overdue case in same department.
    # Add 15 open water complaints in active queue so backlog pressure is unmistakably high.
    for idx in range(15):
        suffix = f"234567{COMPLAINT_ID_ALPHABET[idx]}B"
        extra_comp = _make_complaint(
            f"HF-2026-{suffix}",
            "synthetic_water_supply",
            "Hostel Block B",
            now - timedelta(hours=6 + idx),
            urgency=UrgencyLevel.HIGH,
        )
        await comp_repo.create(extra_comp)
    c_target_backlog = _make_complaint(
        "HF-2026-23456789",
        "synthetic_water_supply",
        "Hostel Block B, Drinking Water Bay",
        now - timedelta(hours=3),
        urgency=UrgencyLevel.HIGH,
    )
    await comp_repo.create(c_target_backlog)

    pred_a = await sla_svc.predict_for_complaint(c_target_backlog.complaint_id, actor_id="off-1")
    assert pred_a.prediction_status == PredictionStatus.COMPLETED
    assert pred_a.is_experimental is True
    assert pred_a.is_already_overdue is False
    assert pred_a.predicted_resolution_days is not None
    assert pred_a.sla_breach_probability is not None
    assert pred_a.sla_breach_probability >= 0.65
    assert pred_a.risk_level in {RiskLevel.HIGH, RiskLevel.CRITICAL}
    assert any("backlog" in f.lower() for f in pred_a.contributing_factors)

    # Also create one genuinely OVERDUE complaint (elapsed 8d > 5d SLA) -> is_already_overdue=True
    c_overdue = _make_complaint(
        "HF-2026-3456789A",
        "synthetic_water_supply",
        "Hostel Block B",
        now - timedelta(days=8),
        status=ComplaintStatus.UNDER_REVIEW,
    )
    await comp_repo.create(c_overdue)
    pred_over = await sla_svc.predict_for_complaint(c_overdue.complaint_id, actor_id="off-1")
    assert pred_over.is_already_overdue is True
    assert pred_over.risk_level in {RiskLevel.HIGH, RiskLevel.CRITICAL}

    overview = await sla_svc.get_sla_analytics_overview(actor_id="off-1")
    assert overview.already_overdue_count >= 1
    assert overview.likely_to_breach_count >= 2

    # Scenario B: Rising locality cluster in Hostel Block B + linked incident >= threshold
    inc_id = uuid4()
    await hist_repo.create_incident(
        IncidentRecord(
            incident_id=inc_id,
            incident_reference="INC-2026-0001",
            title="Hostel Block B Water Outage Cluster",
            category_code="synthetic_water_supply",
            jurisdiction="Synthetic Campus Zone",
            locality="Hostel Block B",
            first_reported_at=now - timedelta(days=1),
            last_reported_at=now,
            complaint_count=0,
            created_at=now,
            updated_at=now,
        )
    )
    for k in range(3):
        cid = f"HF-2026-234567{COMPLAINT_ID_ALPHABET[k]}B"
        await hist_repo.link_complaint_to_incident(
            IncidentComplaintLink(
                id=uuid4(),
                incident_id=inc_id,
                complaint_id=cid,
                relationship_type=IncidentRelationshipType.RELATED,
                linking_reason="Same water outage cluster",
                linked_by_actor="off-1",
                linked_at=now,
            ),
            complaint_reported_at=now - timedelta(hours=6),
            now=now,
        )

    trends = await rec_svc.analyze_trends(window_days=30, min_samples=3)
    assert trends.sufficient_data is True
    water_hostel_trends = [
        t
        for t in trends.trends
        if t.category_code == "synthetic_water_supply" and t.locality == "Hostel Block B"
    ]
    assert water_hostel_trends
    assert water_hostel_trends[0].sufficient_evidence is True
    assert water_hostel_trends[0].recent_count >= 16

    inc_risk = await rec_svc.evaluate_incident_risk(inc_id)
    assert inc_risk.spike_detected is True
    assert inc_risk.recurrence_risk in {RiskLevel.HIGH, RiskLevel.CRITICAL}

    # Scenario C: Sensitive harassment grievance stays under mandatory human review regardless
    c_sensitive = _make_complaint(
        "HF-2026-456789AB",
        "synthetic_campus_safety",
        "North Wing Stairwell",
        now - timedelta(hours=1),
        urgency=UrgencyLevel.URGENT,
    )
    await comp_repo.create(c_sensitive)
    await policy_svc.evaluate(
        PolicyEvaluationInput(
            complaint_id=c_sensitive.complaint_id,
            category_code="synthetic_campus_safety",
            classification_confidence=0.92,
            requested_by_actor_id="stu-sensitive",
            requested_by_actor_type=ActorType.USER,
            protected_identity_ref="tg:stu-secret-99",
        )
    )

    # Scenario D: New sparse department with 0 resolved history refuses prediction cleanly
    c_sparse = _make_complaint(
        "HF-2026-56789ABC",
        "synthetic_new_green",
        "North Wing Solar Roof",
        now - timedelta(hours=2),
    )
    await comp_repo.create(c_sparse)
    pred_d = await sla_svc.predict_for_complaint(
        c_sparse.complaint_id,
        actor_id="off-1",
        department_code="DEPT_SPARSE_NEW",
    )
    assert pred_d.prediction_status == PredictionStatus.INSUFFICIENT_DATA
    assert pred_d.risk_level == RiskLevel.INSUFFICIENT_EVIDENCE
    assert pred_d.predicted_resolution_days is None
    assert pred_d.sla_breach_probability is None
    assert pred_d.insufficient_data_reason is not None

    dept_report = await rec_svc.analyze_departments()
    sparse_dept = next(d for d in dept_report.departments if d.department_code == "dept_sparse_new")
    assert sparse_dept.ranking_eligible is False
    assert sparse_dept.historical_resolved_sample_size == 0

    # Proactive recommendation generation + authorization gates
    recs = await prio_svc.refresh_recommendations(actor_id="off-1")
    assert recs
    assert all(r.requires_human_authorization is True for r in recs)
    assert all(r.status == RecommendationStatus.PENDING_REVIEW for r in recs)

    # Sensitive case MUST emit HUMAN_FOLLOW_UP blocking auto-close
    sens_recs = [r for r in recs if r.complaint_id == c_sensitive.complaint_id]
    assert any(r.recommendation_type == RecommendationType.HUMAN_FOLLOW_UP for r in sens_recs)

    # Supervisor approval succeeds; student/officer cannot approve escalation
    sup_rec = next(
        r for r in recs if r.recommendation_type == RecommendationType.SUPERVISOR_NOTIFICATION
    )
    with pytest.raises(AuthorizationError):
        await prio_svc.review_recommendation(
            sup_rec.recommendation_id,
            decision="approved",
            actor_id="stu-1",
            actor_role=Role.STUDENT,
        )
    with pytest.raises(AuthorizationError):
        await prio_svc.review_recommendation(
            sup_rec.recommendation_id,
            decision="approved",
            actor_id="off-1",
            actor_role=Role.OFFICER,
        )
    approved = await prio_svc.review_recommendation(
        sup_rec.recommendation_id,
        decision="approved",
        actor_id="sup-1",
        actor_role=Role.SUPERVISOR,
        review_notes="Escalated manually to water maintenance lead.",
    )
    assert approved.status == RecommendationStatus.APPROVED
    with pytest.raises(ConflictError):
        await prio_svc.review_recommendation(
            sup_rec.recommendation_id,
            decision="rejected",
            actor_id="sup-1",
            actor_role=Role.SUPERVISOR,
        )

    # Audit entries contain AI_SYSTEM metadata and zero raw complaint descriptions
    entries = await audit.list_entries()
    ai_entries = [e for e in entries if e.actor_type == ActorType.AI_SYSTEM]
    assert ai_entries
    for entry in ai_entries:
        assert entry.component_id is not None
        assert entry.reason is not None
        assert "Detailed citizen grievance" not in str(entry.metadata)


@pytest.mark.asyncio
async def test_recommendation_model_invariant_forbids_bypassing_human_auth() -> None:
    """ProactiveRecommendationRecord rejects requires_human_authorization=False."""
    now = datetime(2026, 12, 3, 12, 0, tzinfo=UTC)
    with pytest.raises(ValueError, match="require human authorization"):
        ProactiveRecommendationRecord(
            recommendation_id=uuid4(),
            recommendation_type=RecommendationType.PRIORITY_REVIEW,
            target_type=RecommendationTargetType.COMPLAINT,
            target_id="HF-2026-23456789",
            risk_level=RiskLevel.HIGH,
            title="Invalid autonomous recommendation",
            reason="Should be rejected by model validator.",
            requires_human_authorization=False,
            source_component="test",
            created_at=now,
            updated_at=now,
        )
