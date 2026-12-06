"""Reproducible time-aware SLA model training, baseline comparison, and artifact saving."""

from __future__ import annotations

import hashlib
import json
import statistics
from collections import Counter, defaultdict
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from uuid import uuid4

import joblib
import numpy as np
import xgboost as xgb
from sklearn.ensemble import HistGradientBoostingClassifier, HistGradientBoostingRegressor
from sklearn.feature_extraction import DictVectorizer
from sklearn.impute import SimpleImputer
from sklearn.linear_model import LogisticRegression, Ridge
from sklearn.pipeline import Pipeline
from sklearn.preprocessing import StandardScaler

from app.core.errors import ValidationAppError
from app.models.historical import HistoricalCaseRecord, ResolutionStatus
from app.models.prediction import (
    FEATURE_SCHEMA_VERSION,
    ModelCandidateMetrics,
    ModelDatasetOrigin,
    PredictiveModelRunRecord,
)
from app.prediction.evaluation.metrics import evaluate_model_predictions
from app.prediction.features.extractor import (
    SYNTHETIC_CATEGORY_DEPARTMENT,
    ObservationInput,
    extract_point_in_time_features,
    resolve_sla_target_days,
)
from app.prediction.training.bundle import MedianHeuristicModel, PredictionModelBundle

_DRIFT_MONITORED_FEATURES = (
    "historical_median_resolution_days",
    "historical_breach_rate",
    "department_open_backlog",
    "category_recent_30d_count",
)


@dataclass(frozen=True, slots=True)
class PreparedTrainingRow:
    """Single chronological resolved record with leak-free point-in-time features."""

    case_id: str
    reported_at: datetime
    resolved_at: datetime
    actual_resolution_days: float
    sla_target_days: float
    breached_sla: int
    feature_dict: dict[str, Any]
    category_code: str
    department_code: str | None


@dataclass(frozen=True, slots=True)
class TrainingResult:
    """Full output of a time-aware training and evaluation run."""

    model_run: PredictiveModelRunRecord
    bundle: PredictionModelBundle
    candidate_metrics: tuple[ModelCandidateMetrics, ...]
    selected_rationale: str
    manifest_path: Path | None
    bundle_path: Path | None


def _ensure_utc(dt: datetime) -> datetime:
    if dt.tzinfo is None or dt.utcoffset() is None:
        return dt.replace(tzinfo=UTC)
    return dt.astimezone(UTC)


def _deterministic_urgency_for_training(case: HistoricalCaseRecord) -> str:
    """Derive non-PII urgency indicator consistently from normalized historical text."""
    text = f"{case.summary} {case.description}".lower()
    if case.is_sensitive or "safety" in text or "harassment" in text or "spark" in text:
        return "urgent"
    if "burst" in text or "flood" in text or "overflowing" in text or "stagnant" in text:
        return "high"
    if "delay" in text or "pending" in text:
        return "normal"
    return "normal"


def prepare_temporal_dataset(
    historical_cases: Sequence[HistoricalCaseRecord],
    *,
    category_sla_overrides: dict[str, float] | None = None,
    fallback_sla_days: float = 7.0,
) -> list[PreparedTrainingRow]:
    """Build strictly chronological point-in-time training observations without leakage."""
    ordered = sorted(
        historical_cases,
        key=lambda c: (_ensure_utc(c.reported_at), c.historical_case_id),
    )

    rows: list[PreparedTrainingRow] = []
    # Maintain chronological history slice as we walk forward in reported_at order.
    seen_history: list[HistoricalCaseRecord] = []

    for case in ordered:
        reported_utc = _ensure_utc(case.reported_at)
        if case.resolved_at is not None and case.resolution_status in {
            ResolutionStatus.RESOLVED,
            ResolutionStatus.CLOSED,
        }:
            resolved_utc = _ensure_utc(case.resolved_at)
            duration_days = max(0.0, (resolved_utc - reported_utc).total_seconds() / 86400.0)
            cat_norm = case.category_code.strip().lower()
            override = (
                category_sla_overrides.get(cat_norm) if category_sla_overrides is not None else None
            )
            sla_days = resolve_sla_target_days(
                cat_norm,
                configured_sla_days=override,
                fallback_sla_days=fallback_sla_days,
            )
            dept_code = case.department_code or SYNTHETIC_CATEGORY_DEPARTMENT.get(cat_norm)
            obs = ObservationInput(
                category_code=cat_norm,
                subcategory_code=case.subcategory_code,
                department_code=dept_code,
                jurisdiction=case.jurisdiction,
                taluka=case.taluka,
                locality=case.locality,
                urgency=_deterministic_urgency_for_training(case),
                reported_at=reported_utc,
                sla_target_days=sla_days,
                incident_complaint_count=0,
            )
            snap = extract_point_in_time_features(
                obs,
                historical_cases=seen_history,
                reference_time=reported_utc,
                category_sla_overrides=category_sla_overrides,
                fallback_sla_days=fallback_sla_days,
            )
            rows.append(
                PreparedTrainingRow(
                    case_id=case.historical_case_id,
                    reported_at=reported_utc,
                    resolved_at=resolved_utc,
                    actual_resolution_days=round(duration_days, 4),
                    sla_target_days=sla_days,
                    breached_sla=1 if duration_days > sla_days else 0,
                    feature_dict=snap.to_model_features(),
                    category_code=cat_norm,
                    department_code=dept_code.strip().lower() if dept_code else None,
                )
            )
        seen_history.append(case)

    return rows


def chronological_split(
    rows: Sequence[PreparedTrainingRow],
    *,
    train_ratio: float = 0.60,
    val_ratio: float = 0.20,
) -> tuple[list[PreparedTrainingRow], list[PreparedTrainingRow], list[PreparedTrainingRow]]:
    """Split strictly ordered rows chronologically without random shuffling."""
    total = len(rows)
    if total < 30:
        raise ValidationAppError(
            f"At least 30 chronological resolved cases are required for split (got {total}).",
            code="insufficient_training_samples",
        )
    ordered = sorted(rows, key=lambda r: (r.reported_at, r.case_id))
    train_end = int(total * train_ratio)
    val_end = int(total * (train_ratio + val_ratio))
    train_rows = ordered[:train_end]
    val_rows = ordered[train_end:val_end]
    test_rows = ordered[val_end:]
    if not train_rows or not val_rows or not test_rows:
        raise ValidationAppError(
            "Chronological split produced an empty partition.",
            code="invalid_temporal_split",
        )
    if train_rows[-1].reported_at > val_rows[0].reported_at:
        raise ValueError("Temporal split integrity violation between train and validation.")
    if val_rows[-1].reported_at > test_rows[0].reported_at:
        raise ValueError("Temporal split integrity violation between validation and test.")
    return train_rows, val_rows, test_rows


def _fit_median_baseline(train_rows: Sequence[PreparedTrainingRow]) -> MedianHeuristicModel:
    by_cat_days: dict[str, list[float]] = defaultdict(list)
    by_cat_breaches: dict[str, list[int]] = defaultdict(list)
    all_days: list[float] = []
    all_breaches: list[int] = []
    for row in train_rows:
        by_cat_days[row.category_code].append(row.actual_resolution_days)
        by_cat_breaches[row.category_code].append(row.breached_sla)
        all_days.append(row.actual_resolution_days)
        all_breaches.append(row.breached_sla)
    return MedianHeuristicModel(
        category_median_days={k: round(statistics.median(v), 4) for k, v in by_cat_days.items()},
        category_breach_rate={k: round(statistics.fmean(v), 4) for k, v in by_cat_breaches.items()},
        global_median_days=round(statistics.median(all_days), 4),
        global_breach_rate=round(statistics.fmean(all_breaches), 4),
    )


def _sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        while chunk := handle.read(65536):
            digest.update(chunk)
    return digest.hexdigest()


def train_and_evaluate_sla_models(
    historical_cases: Sequence[HistoricalCaseRecord],
    *,
    model_version: str = "sla-model-1.0.0",
    training_dataset_version: str = "synthetic_seed_v1",
    trained_by: str = "system:trainer",
    artifacts_dir: Path | None = None,
    category_sla_overrides: dict[str, float] | None = None,
    fallback_sla_days: float = 7.0,
    now: datetime | None = None,
) -> TrainingResult:
    """Train, compare, select, and optionally persist versioned SLA regression + risk models."""
    resolved_now = _ensure_utc(now if now is not None else datetime.now(UTC))
    prepared = prepare_temporal_dataset(
        historical_cases,
        category_sla_overrides=category_sla_overrides,
        fallback_sla_days=fallback_sla_days,
    )
    train_rows, val_rows, test_rows = chronological_split(prepared)

    y_train_cls = np.asarray([r.breached_sla for r in train_rows], dtype=int)
    if np.unique(y_train_cls).size < 2:
        raise ValidationAppError(
            "Training partition contains only one class; both SLA-met and SLA-breach cases "
            "are required.",
            code="single_class_training_data",
        )

    train_dicts = [r.feature_dict for r in train_rows]
    val_dicts = [r.feature_dict for r in val_rows]
    test_dicts = [r.feature_dict for r in test_rows]

    y_train_days = np.asarray([r.actual_resolution_days for r in train_rows], dtype=float)
    y_val_days = [r.actual_resolution_days for r in val_rows]
    y_test_days = [r.actual_resolution_days for r in test_rows]
    y_val_cls = [r.breached_sla for r in val_rows]
    y_test_cls = [r.breached_sla for r in test_rows]

    # 1. Baseline 1: Median + Empirical Heuristic
    heuristic = _fit_median_baseline(train_rows)

    vectorizer = DictVectorizer(sparse=False)
    x_train = vectorizer.fit_transform(train_dicts)
    x_val = vectorizer.transform(val_dicts)
    x_test = vectorizer.transform(test_dicts)

    # 2. Baseline 2: Ridge + Logistic Regression with median imputation & scaling
    ridge_reg = Pipeline(
        [
            ("imputer", SimpleImputer(strategy="median")),
            ("scaler", StandardScaler()),
            ("model", Ridge(alpha=1.0, random_state=42)),
        ]
    )
    ridge_reg.fit(x_train, y_train_days)

    logit_cls = Pipeline(
        [
            ("imputer", SimpleImputer(strategy="median")),
            ("scaler", StandardScaler()),
            ("model", LogisticRegression(max_iter=1000, random_state=42)),
        ]
    )
    logit_cls.fit(x_train, y_train_cls)

    # 3. Candidate 1: scikit-learn HistGradientBoosting
    hgb_reg = HistGradientBoostingRegressor(
        max_iter=80,
        max_depth=4,
        min_samples_leaf=10,
        random_state=42,
    )
    hgb_reg.fit(x_train, y_train_days)

    hgb_cls = HistGradientBoostingClassifier(
        max_iter=80,
        max_depth=4,
        min_samples_leaf=10,
        random_state=42,
    )
    hgb_cls.fit(x_train, y_train_cls)

    # 4. Candidate 2: XGBoost (regularized shallow trees for tabular stability, n_jobs=1)
    xgb_reg = xgb.XGBRegressor(
        n_estimators=60,
        max_depth=3,
        min_child_weight=5,
        learning_rate=0.05,
        subsample=0.85,
        colsample_bytree=0.85,
        reg_lambda=5.0,
        random_state=42,
        n_jobs=1,
    )
    xgb_reg.fit(x_train, y_train_days)

    xgb_cls = xgb.XGBClassifier(
        n_estimators=60,
        max_depth=3,
        min_child_weight=5,
        learning_rate=0.05,
        subsample=0.85,
        colsample_bytree=0.85,
        reg_lambda=5.0,
        eval_metric="logloss",
        random_state=42,
        n_jobs=1,
    )
    xgb_cls.fit(x_train, y_train_cls)

    candidates: dict[str, tuple[Any, Any]] = {
        "median_heuristic_baseline": (heuristic, heuristic),
        "ridge_logistic_baseline": (ridge_reg, logit_cls),
        "hist_gradient_boosting": (hgb_reg, hgb_cls),
        "xgboost": (xgb_reg, xgb_cls),
    }

    all_metrics: list[ModelCandidateMetrics] = []
    val_scores: dict[str, tuple[float, ModelCandidateMetrics]] = {}
    val_predictions_by_family: dict[str, list[float]] = {}

    for family, (reg_model, cls_model) in candidates.items():
        if family == "median_heuristic_baseline":
            val_days_pred = heuristic.predict_days(val_dicts).tolist()
            val_prob_pred = heuristic.predict_breach_proba(val_dicts).tolist()
            test_days_pred = heuristic.predict_days(test_dicts).tolist()
            test_prob_pred = heuristic.predict_breach_proba(test_dicts).tolist()
        else:
            val_days_pred = np.clip(reg_model.predict(x_val), 0.0, None).tolist()
            val_prob_pred = np.clip(cls_model.predict_proba(x_val)[:, 1], 0.01, 0.99).tolist()
            test_days_pred = np.clip(reg_model.predict(x_test), 0.0, None).tolist()
            test_prob_pred = np.clip(cls_model.predict_proba(x_test)[:, 1], 0.01, 0.99).tolist()

        val_predictions_by_family[family] = val_days_pred
        val_m = evaluate_model_predictions(
            model_family=family,
            split_name="validation",
            y_true_days=y_val_days,
            y_pred_days=val_days_pred,
            y_true_breach=y_val_cls,
            y_pred_breach_prob=val_prob_pred,
        )
        test_m = evaluate_model_predictions(
            model_family=family,
            split_name="test",
            y_true_days=y_test_days,
            y_pred_days=test_days_pred,
            y_true_breach=y_test_cls,
            y_pred_breach_prob=test_prob_pred,
        )
        all_metrics.extend((val_m, test_m))
        composite_loss = val_m.rmse_days + 2.0 * val_m.brier_score
        val_scores[family] = (composite_loss, val_m)

    # Select winning candidate objectively via validation composite score (lowest RMSE + Brier).
    selected_family = min(val_scores.keys(), key=lambda f: val_scores[f][0])
    win_loss, win_val_m = val_scores[selected_family]
    base_loss, base_val_m = val_scores["median_heuristic_baseline"]
    selected_rationale = (
        f"Selected '{selected_family}' on validation composite score ({win_loss:.4f} vs "
        f"median baseline {base_loss:.4f}; val_rmse={win_val_m.rmse_days:.3f}, "
        f"val_brier={win_val_m.brier_score:.4f}, baseline_rmse={base_val_m.rmse_days:.3f})."
    )

    win_residuals = np.asarray(y_val_days, dtype=float) - np.asarray(
        val_predictions_by_family[selected_family], dtype=float
    )
    low_err = round(float(np.quantile(np.abs(win_residuals), 0.25)), 3)
    high_err = round(float(np.quantile(np.abs(win_residuals), 0.75)), 3)

    any_synthetic = any(c.is_synthetic for c in historical_cases)
    all_synthetic = bool(historical_cases) and all(c.is_synthetic for c in historical_cases)
    dataset_origin = (
        ModelDatasetOrigin.SYNTHETIC
        if all_synthetic
        else (ModelDatasetOrigin.MIXED if any_synthetic else ModelDatasetOrigin.INSTITUTIONAL)
    )
    # Classify as experimental whenever synthetic records exist OR sample count is small (< 2000).
    is_experimental = any_synthetic or len(prepared) < 2000

    cat_counts = dict(Counter(r.category_code for r in train_rows))
    dept_counts = dict(Counter(r.department_code for r in train_rows if r.department_code))
    baseline_dists: dict[str, list[float]] = {
        feat: [
            float(d[feat])
            for d in train_dicts
            if d.get(feat) is not None and not np.isnan(float(d[feat]))
        ]
        for feat in _DRIFT_MONITORED_FEATURES
    }

    metrics_payload: dict[str, Any] = {
        "selected_model_family": selected_family,
        "selected_rationale": selected_rationale,
        "temporal_split_boundaries": {
            "train_start": train_rows[0].reported_at.isoformat(),
            "train_end": train_rows[-1].reported_at.isoformat(),
            "val_start": val_rows[0].reported_at.isoformat(),
            "val_end": val_rows[-1].reported_at.isoformat(),
            "test_start": test_rows[0].reported_at.isoformat(),
            "test_end": test_rows[-1].reported_at.isoformat(),
        },
        "candidates": [m.model_dump(mode="json") for m in all_metrics],
    }

    win_reg, win_cls = candidates[selected_family]
    bundle = PredictionModelBundle(
        model_version=model_version,
        model_family=selected_family,
        feature_schema_version=FEATURE_SCHEMA_VERSION,
        training_dataset_version=training_dataset_version,
        dataset_origin=dataset_origin.value,
        is_experimental=is_experimental,
        vectorizer=None if selected_family == "median_heuristic_baseline" else vectorizer,
        regressor=win_reg,
        classifier=win_cls,
        heuristic_baseline=heuristic,
        residual_low_offset_days=low_err,
        residual_high_offset_days=max(low_err, high_err),
        category_sample_counts=cat_counts,
        department_sample_counts=dept_counts,
        total_training_samples=len(train_rows),
        baseline_numeric_distributions=baseline_dists,
        metrics_summary=metrics_payload,
        trained_at_iso=resolved_now.isoformat(),
    )

    bundle_path: Path | None = None
    manifest_path: Path | None = None
    checksum_sha256 = hashlib.sha256(
        json.dumps(metrics_payload, sort_keys=True).encode("utf-8")
    ).hexdigest()

    if artifacts_dir is not None:
        version_dir = artifacts_dir / model_version
        version_dir.mkdir(parents=True, exist_ok=True)
        bundle_path = version_dir / "model_bundle.joblib"
        manifest_path = version_dir / "manifest.json"
        joblib.dump(bundle, bundle_path, compress=3)
        checksum_sha256 = _sha256_file(bundle_path)
        manifest_doc = {
            "model_version": model_version,
            "model_family": selected_family,
            "feature_schema_version": FEATURE_SCHEMA_VERSION,
            "training_dataset_version": training_dataset_version,
            "dataset_origin": dataset_origin.value,
            "is_experimental": is_experimental,
            "bundle_filename": "model_bundle.joblib",
            "artifact_checksum_sha256": checksum_sha256,
            "train_sample_count": len(train_rows),
            "validation_sample_count": len(val_rows),
            "test_sample_count": len(test_rows),
            "trained_by": trained_by,
            "trained_at": resolved_now.isoformat(),
            "metrics": metrics_payload,
        }
        manifest_path.write_text(json.dumps(manifest_doc, indent=2), encoding="utf-8")

    model_run = PredictiveModelRunRecord(
        id=uuid4(),
        model_version=model_version,
        model_family=selected_family,
        feature_schema_version=FEATURE_SCHEMA_VERSION,
        training_dataset_version=training_dataset_version,
        dataset_origin=dataset_origin,
        is_experimental=is_experimental,
        artifact_path=f"{model_version}/model_bundle.joblib" if bundle_path is not None else None,
        artifact_checksum_sha256=checksum_sha256,
        train_sample_count=len(train_rows),
        validation_sample_count=len(val_rows),
        test_sample_count=len(test_rows),
        metrics=metrics_payload,
        training_config={
            "train_ratio": 0.60,
            "val_ratio": 0.20,
            "test_ratio": 0.20,
            "fallback_sla_days": fallback_sla_days,
            "random_state": 42,
        },
        is_active=True,
        trained_by=trained_by,
        created_at=resolved_now,
    )
    return TrainingResult(
        model_run=model_run,
        bundle=bundle,
        candidate_metrics=tuple(all_metrics),
        selected_rationale=selected_rationale,
        manifest_path=manifest_path,
        bundle_path=bundle_path,
    )
