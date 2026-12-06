"""Regression, classification, calibration, and PSI drift metrics for SLA modeling."""

from __future__ import annotations

import math
from collections.abc import Mapping, Sequence

import numpy as np
from pydantic import BaseModel, ConfigDict, Field
from sklearn.metrics import (
    brier_score_loss,
    f1_score,
    mean_absolute_error,
    precision_score,
    recall_score,
    roc_auc_score,
    root_mean_squared_error,
)

from app.models.prediction import CalibrationBinSummary, ModelCandidateMetrics


class DriftFeatureReport(BaseModel):
    """Per-feature PSI distribution shift summary against training baseline."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    feature_name: str
    psi: float | None = Field(default=None, ge=0.0)
    status: str
    baseline_mean: float | None = None
    recent_mean: float | None = None


class ModelDriftReport(BaseModel):
    """Monitoring summary comparing live feature distributions against training baseline."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    model_version: str
    sample_count: int = Field(ge=0)
    minimum_required_samples: int = Field(ge=1)
    sufficient_samples: bool
    overall_status: str
    feature_reports: tuple[DriftFeatureReport, ...] = ()
    note: str


def compute_calibration_metrics(
    y_true: Sequence[int] | np.ndarray,
    y_prob: Sequence[float] | np.ndarray,
    *,
    num_bins: int = 5,
) -> tuple[float, float, tuple[CalibrationBinSummary, ...]]:
    """Compute Brier score and Expected Calibration Error across equal-width probability bins."""
    arr_true = np.asarray(y_true, dtype=float)
    arr_prob = np.clip(np.asarray(y_prob, dtype=float), 0.0, 1.0)
    if arr_true.size == 0:
        return 0.0, 0.0, ()

    brier = float(brier_score_loss(arr_true, arr_prob))
    bins: list[CalibrationBinSummary] = []
    ece = 0.0
    total = float(arr_true.size)

    for idx in range(num_bins):
        low = idx / num_bins
        high = (idx + 1) / num_bins
        if idx == num_bins - 1:
            mask = (arr_prob >= low) & (arr_prob <= high)
        else:
            mask = (arr_prob >= low) & (arr_prob < high)
        count = int(np.sum(mask))
        if count == 0:
            bins.append(
                CalibrationBinSummary(
                    bin_lower=round(low, 2),
                    bin_upper=round(high, 2),
                    sample_count=0,
                    mean_predicted_prob=None,
                    empirical_positive_rate=None,
                )
            )
            continue
        mean_pred = float(np.mean(arr_prob[mask]))
        emp_rate = float(np.mean(arr_true[mask]))
        ece += (count / total) * abs(mean_pred - emp_rate)
        bins.append(
            CalibrationBinSummary(
                bin_lower=round(low, 2),
                bin_upper=round(high, 2),
                sample_count=count,
                mean_predicted_prob=round(mean_pred, 4),
                empirical_positive_rate=round(emp_rate, 4),
            )
        )

    return round(brier, 4), round(ece, 4), tuple(bins)


def evaluate_model_predictions(
    *,
    model_family: str,
    split_name: str,
    y_true_days: Sequence[float],
    y_pred_days: Sequence[float],
    y_true_breach: Sequence[int],
    y_pred_breach_prob: Sequence[float],
    decision_threshold: float = 0.5,
) -> ModelCandidateMetrics:
    """Compute regression, classification, and calibration metrics for one model split."""
    n = len(y_true_days)
    if n == 0:
        return ModelCandidateMetrics(
            model_family=model_family,
            split_name=split_name,
            sample_count=0,
            mae_days=0.0,
            rmse_days=0.0,
            precision=0.0,
            recall=0.0,
            f1_score=0.0,
            roc_auc=None,
            brier_score=0.0,
            expected_calibration_error=0.0,
            calibration_bins=(),
        )

    arr_true_d = np.asarray(y_true_days, dtype=float)
    arr_pred_d = np.clip(np.asarray(y_pred_days, dtype=float), 0.0, None)
    arr_true_c = np.asarray(y_true_breach, dtype=int)
    arr_prob_c = np.clip(np.asarray(y_pred_breach_prob, dtype=float), 0.0, 1.0)
    arr_pred_cls = (arr_prob_c >= decision_threshold).astype(int)

    mae = float(mean_absolute_error(arr_true_d, arr_pred_d))
    rmse = float(root_mean_squared_error(arr_true_d, arr_pred_d))
    prec = float(precision_score(arr_true_c, arr_pred_cls, zero_division=0))
    rec = float(recall_score(arr_true_c, arr_pred_cls, zero_division=0))
    f1 = float(f1_score(arr_true_c, arr_pred_cls, zero_division=0))

    roc_auc: float | None = None
    if np.unique(arr_true_c).size >= 2:
        roc_auc = round(float(roc_auc_score(arr_true_c, arr_prob_c)), 4)

    brier, ece, bins = compute_calibration_metrics(arr_true_c, arr_prob_c)

    return ModelCandidateMetrics(
        model_family=model_family,
        split_name=split_name,
        sample_count=n,
        mae_days=round(mae, 4),
        rmse_days=round(rmse, 4),
        precision=round(prec, 4),
        recall=round(rec, 4),
        f1_score=round(f1, 4),
        roc_auc=roc_auc,
        brier_score=brier,
        expected_calibration_error=ece,
        calibration_bins=bins,
    )


def compute_feature_drift_psi(
    *,
    model_version: str,
    baseline_distributions: Mapping[str, Sequence[float]],
    recent_observations: Mapping[str, Sequence[float]],
    minimum_required_samples: int = 20,
) -> ModelDriftReport:
    """Compute Population Stability Index (PSI) across numeric model features safely."""
    sample_counts = [len(v) for v in recent_observations.values() if v]
    max_recent = max(sample_counts, default=0)

    if max_recent < minimum_required_samples:
        return ModelDriftReport(
            model_version=model_version,
            sample_count=max_recent,
            minimum_required_samples=minimum_required_samples,
            sufficient_samples=False,
            overall_status="insufficient_samples",
            feature_reports=(),
            note=(
                f"Drift monitoring requires at least {minimum_required_samples} recent "
                f"predictions (observed {max_recent})."
            ),
        )

    reports: list[DriftFeatureReport] = []
    worst_psi = 0.0

    for feat_name, base_vals in sorted(baseline_distributions.items()):
        rec_vals = recent_observations.get(feat_name, ())
        base_clean = [float(x) for x in base_vals if math.isfinite(float(x))]
        rec_clean = [float(x) for x in rec_vals if math.isfinite(float(x))]
        if len(base_clean) < 10 or len(rec_clean) < minimum_required_samples:
            reports.append(
                DriftFeatureReport(
                    feature_name=feat_name,
                    psi=None,
                    status="insufficient_samples",
                    baseline_mean=round(float(np.mean(base_clean)), 4) if base_clean else None,
                    recent_mean=round(float(np.mean(rec_clean)), 4) if rec_clean else None,
                )
            )
            continue

        arr_base = np.asarray(base_clean, dtype=float)
        arr_rec = np.asarray(rec_clean, dtype=float)
        quantiles = np.quantile(arr_base, [0.0, 0.25, 0.5, 0.75, 1.0])
        edges = np.unique(quantiles)
        if edges.size < 2:
            psi_val = 0.0
        else:
            edges[0] = -float("inf")
            edges[-1] = float("inf")
            base_counts, _ = np.histogram(arr_base, bins=edges)
            rec_counts, _ = np.histogram(arr_rec, bins=edges)
            eps = 1e-4
            base_props = np.clip(base_counts / max(1, arr_base.size), eps, 1.0)
            rec_props = np.clip(rec_counts / max(1, arr_rec.size), eps, 1.0)
            psi_val = float(np.sum((rec_props - base_props) * np.log(rec_props / base_props)))
            psi_val = round(max(0.0, psi_val), 4)

        worst_psi = max(worst_psi, psi_val)
        status = "stable" if psi_val < 0.1 else ("moderate_shift" if psi_val < 0.25 else "drift")
        reports.append(
            DriftFeatureReport(
                feature_name=feat_name,
                psi=psi_val,
                status=status,
                baseline_mean=round(float(np.mean(arr_base)), 4),
                recent_mean=round(float(np.mean(arr_rec)), 4),
            )
        )

    overall = (
        "stable"
        if worst_psi < 0.1
        else ("moderate_shift" if worst_psi < 0.25 else "significant_drift")
    )
    return ModelDriftReport(
        model_version=model_version,
        sample_count=max_recent,
        minimum_required_samples=minimum_required_samples,
        sufficient_samples=True,
        overall_status=overall,
        feature_reports=tuple(reports),
        note="PSI drift evaluated over non-PII numeric features relative to training split.",
    )
