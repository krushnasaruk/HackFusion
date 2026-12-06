"""Unit tests for Phase 7 feature engineering, temporal split, evaluation, and artifacts."""

from __future__ import annotations

import importlib.util
import json
import sys
from datetime import UTC, datetime, timedelta
from pathlib import Path
from uuid import uuid4

import pytest

from app.core.config import Settings
from app.core.errors import ServiceUnavailableError, ValidationAppError
from app.models.historical import HistoricalCaseRecord, ResolutionStatus
from app.models.prediction import (
    FeatureVectorSnapshot,
    ModelDatasetOrigin,
    PredictionStatus,
    RiskLevel,
    validate_no_pii_features,
)
from app.prediction.evaluation.metrics import compute_feature_drift_psi
from app.prediction.features.extractor import (
    ObservationInput,
    extract_point_in_time_features,
)
from app.prediction.training.pipeline import (
    chronological_split,
    prepare_temporal_dataset,
    train_and_evaluate_sla_models,
)
from app.prediction.training.registry import ModelArtifactRegistry

REPO_ROOT = Path(__file__).resolve().parents[3]
TRAIN_SCRIPT = REPO_ROOT / "scripts" / "train_sla_model.py"
HIST_CSV = REPO_ROOT / "datasets" / "mock_grievance_history.csv"
SUPP_CSV = REPO_ROOT / "datasets" / "mock_sla_training_supplement.csv"


def _load_cases_helper() -> list[HistoricalCaseRecord]:
    spec = importlib.util.spec_from_file_location("train_sla_helper", TRAIN_SCRIPT)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    sys.modules["train_sla_helper"] = mod
    try:
        spec.loader.exec_module(mod)
        cases: list[HistoricalCaseRecord] = mod.load_historical_cases_from_csv(HIST_CSV)
        if SUPP_CSV.exists():
            cases.extend(mod.load_historical_cases_from_csv(SUPP_CSV))
        return cases
    finally:
        sys.modules.pop("train_sla_helper", None)


def _make_hist(
    cid: str,
    cat: str,
    dept: str | None,
    rep: datetime,
    res_days: float | None,
) -> HistoricalCaseRecord:
    return HistoricalCaseRecord(
        id=uuid4(),
        historical_case_id=cid,
        category_code=cat,
        subcategory_code="sub_a",
        description=f"Synthetic item {cid}",
        summary=f"Summary {cid}",
        locality="Hostel Block B",
        landmark="Bay 1",
        jurisdiction="Synthetic Campus Zone",
        taluka="Taluka Alpha",
        reported_at=rep,
        resolved_at=(rep + timedelta(days=res_days)) if res_days is not None else None,
        resolution_status=(
            ResolutionStatus.RESOLVED if res_days is not None else ResolutionStatus.PENDING
        ),
        resolution_summary="Done" if res_days is not None else None,
        department_code=dept,
        is_sensitive=False,
        source_type="synthetic_unit",
        is_synthetic=True,
        source_version="unit-v1",
        raw_record={},
        content_hash="a" * 64,
        created_at=rep,
        updated_at=rep,
    )


def test_feature_engineering_point_in_time_isolation_and_pii_guard() -> None:
    """Features must exclude future observations, handle missing slots, and block PII."""
    base = datetime(2026, 1, 1, 9, 0, tzinfo=UTC)
    history = [
        _make_hist("H-1", "synthetic_water_supply", "DEPT_W", base + timedelta(days=1), 4.0),
        _make_hist("H-2", "synthetic_water_supply", "DEPT_W", base + timedelta(days=2), 8.0),
        # Pending case visible before cutoff contributes to backlog.
        _make_hist("H-3", "synthetic_water_supply", "DEPT_W", base + timedelta(days=3), None),
        # Future observation AFTER target cutoff must NEVER leak into target features.
        _make_hist("H-FUT", "synthetic_water_supply", "DEPT_W", base + timedelta(days=20), 99.0),
    ]

    obs = ObservationInput(
        category_code="synthetic_water_supply",
        subcategory_code=None,
        department_code=None,  # Missing department handled gracefully
        jurisdiction=None,
        taluka=None,
        locality="Hostel Block B",
        urgency="high",
        reported_at=base + timedelta(days=10, hours=14),
        sla_target_days=5.0,
        incident_complaint_count=2,
    )
    snap = extract_point_in_time_features(
        obs,
        historical_cases=history,
        reference_time=base + timedelta(days=10, hours=14),
    )
    assert isinstance(snap, FeatureVectorSnapshot)
    assert snap.historical_category_sample_count == 2  # H-FUT excluded cleanly
    assert snap.historical_median_resolution_days == 6.0  # median(4, 8), not 99
    assert snap.has_missing_department is True
    assert snap.incident_complaint_count == 2

    model_dict = snap.to_model_features()
    assert model_dict["department_code"] == "__missing__"
    assert "complaint_id" not in model_dict
    assert "description" not in model_dict

    with pytest.raises(ValueError, match="forbidden identifier/PII"):
        validate_no_pii_features({"complaint_id": "HF-2026-23456789", "x": 1.0})


def test_training_rejects_tiny_dataset_and_enforces_chronological_split() -> None:
    """Training refuses <30 rows and enforces strict chronological order across splits."""
    base = datetime(2026, 1, 1, 8, 0, tzinfo=UTC)
    tiny = [
        _make_hist(f"H-{i}", "synthetic_water_supply", "D1", base + timedelta(days=i), 3.0)
        for i in range(10)
    ]
    with pytest.raises(ValidationAppError, match="At least 30 chronological resolved cases"):
        train_and_evaluate_sla_models(tiny)

    # Single-class split raises cleanly instead of fitting broken classifier.
    single_class = [
        _make_hist(f"H-{i}", "synthetic_water_supply", "D1", base + timedelta(days=i), 1.5)
        for i in range(40)
    ]
    with pytest.raises(ValidationAppError, match="only one class"):
        train_and_evaluate_sla_models(single_class)


def test_time_aware_training_reproducibility_baseline_comparison_and_artifacts(
    tmp_path: Path,
) -> None:
    """Verify reproducible training, baseline comparison, calibration metrics, and checksums."""
    cases = _load_cases_helper()
    prepared = prepare_temporal_dataset(cases)
    train_r, val_r, test_r = chronological_split(prepared)
    assert train_r[-1].reported_at <= val_r[0].reported_at <= test_r[0].reported_at

    art_dir = tmp_path / "artifacts"
    fixed_now = datetime(2026, 12, 3, 12, 0, tzinfo=UTC)
    res_a = train_and_evaluate_sla_models(
        cases,
        model_version="sla-test-v1",
        training_dataset_version="synthetic_seed_v1+phase7_sla_v1",
        artifacts_dir=art_dir,
        now=fixed_now,
    )
    res_b = train_and_evaluate_sla_models(
        cases,
        model_version="sla-test-v1",
        training_dataset_version="synthetic_seed_v1+phase7_sla_v1",
        artifacts_dir=tmp_path / "artifacts_b",
        now=fixed_now,
    )
    assert res_a.model_run.is_experimental is True
    assert res_a.model_run.dataset_origin == ModelDatasetOrigin.SYNTHETIC
    assert res_a.model_run.artifact_checksum_sha256 == res_b.model_run.artifact_checksum_sha256

    families_seen = {m.model_family for m in res_a.candidate_metrics}
    assert {
        "median_heuristic_baseline",
        "ridge_logistic_baseline",
        "hist_gradient_boosting",
        "xgboost",
    } == families_seen

    test_metrics = {m.model_family: m for m in res_a.candidate_metrics if m.split_name == "test"}
    assert test_metrics["xgboost"].roc_auc is not None
    assert test_metrics["median_heuristic_baseline"].roc_auc is not None
    assert test_metrics["xgboost"].roc_auc > test_metrics["median_heuristic_baseline"].roc_auc
    assert test_metrics["xgboost"].rmse_days < test_metrics["median_heuristic_baseline"].rmse_days
    assert len(test_metrics["xgboost"].calibration_bins) == 5

    # Checksum-verified artifact loading succeeds; tampered binary fails closed cleanly.
    registry = ModelArtifactRegistry(art_dir, "sla-test-v1")
    loaded = registry.load_active_bundle()
    assert loaded.model_version == "sla-test-v1"
    assert res_a.bundle_path is not None

    res_a.bundle_path.write_bytes(b"corrupted-binary-payload")
    registry_corrupt = ModelArtifactRegistry(art_dir, "sla-test-v1")
    with pytest.raises(ServiceUnavailableError, match="integrity checksum"):
        registry_corrupt.load_active_bundle()

    missing_reg = ModelArtifactRegistry(art_dir, "missing-v9")
    with pytest.raises(ServiceUnavailableError, match="unavailable"):
        missing_reg.load_active_bundle()


def test_drift_psi_monitoring_guards_and_shift_detection() -> None:
    """Verify PSI drift refuses sparse samples and flags genuine distribution shifts."""
    baseline = {
        "department_open_backlog": [float(i % 6) for i in range(100)],
        "historical_breach_rate": [0.2 + 0.01 * (i % 10) for i in range(100)],
    }
    sparse_report = compute_feature_drift_psi(
        model_version="sla-test-v1",
        baseline_distributions=baseline,
        recent_observations={"department_open_backlog": [1.0, 2.0]},
        minimum_required_samples=20,
    )
    assert sparse_report.sufficient_samples is False
    assert sparse_report.overall_status == "insufficient_samples"

    shifted_report = compute_feature_drift_psi(
        model_version="sla-test-v1",
        baseline_distributions=baseline,
        recent_observations={
            "department_open_backlog": [30.0 + float(i % 4) for i in range(40)],
            "historical_breach_rate": [0.85 for _ in range(40)],
        },
        minimum_required_samples=20,
    )
    assert shifted_report.sufficient_samples is True
    assert shifted_report.overall_status == "significant_drift"


def test_settings_validate_phase7_thresholds() -> None:
    """Risk band thresholds reject unsorted or non-finite values cleanly."""
    ok = Settings.for_testing(
        sla_risk_moderate_threshold=0.30,
        sla_risk_high_threshold=0.60,
        sla_risk_critical_threshold=0.90,
    )
    assert ok.sla_risk_high_threshold == 0.60
    with pytest.raises(ValueError, match="0 < moderate < high < critical"):
        Settings.for_testing(
            sla_risk_moderate_threshold=0.70,
            sla_risk_high_threshold=0.60,
            sla_risk_critical_threshold=0.90,
        )
    _ = json, PredictionStatus, RiskLevel
