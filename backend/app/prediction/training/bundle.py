"""Serializable versioned SLA model bundle definition."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

import numpy as np


@dataclass(slots=True)
class MedianHeuristicModel:
    """Category-level + global median duration and empirical breach-rate baseline."""

    category_median_days: dict[str, float]
    category_breach_rate: dict[str, float]
    global_median_days: float
    global_breach_rate: float

    def predict_days(self, feature_dicts: list[dict[str, Any]]) -> np.ndarray:
        """Predict resolution duration using historical category or global median."""
        preds = [
            self.category_median_days.get(
                str(item.get("category_code", "")).lower(),
                self.global_median_days,
            )
            for item in feature_dicts
        ]
        return np.asarray(preds, dtype=float)

    def predict_breach_proba(self, feature_dicts: list[dict[str, Any]]) -> np.ndarray:
        """Predict breach probability using empirical category or global breach frequency."""
        probs = [
            self.category_breach_rate.get(
                str(item.get("category_code", "")).lower(),
                self.global_breach_rate,
            )
            for item in feature_dicts
        ]
        clipped: np.ndarray = np.clip(np.asarray(probs, dtype=float), 0.01, 0.99)
        return clipped


@dataclass(slots=True)
class PredictionModelBundle:
    """Self-contained trained regression + breach classifier bundle with metadata."""

    model_version: str
    model_family: str
    feature_schema_version: str
    training_dataset_version: str
    dataset_origin: str
    is_experimental: bool
    vectorizer: Any | None
    regressor: Any
    classifier: Any
    heuristic_baseline: MedianHeuristicModel
    residual_low_offset_days: float
    residual_high_offset_days: float
    category_sample_counts: dict[str, int]
    department_sample_counts: dict[str, int]
    total_training_samples: int
    baseline_numeric_distributions: dict[str, list[float]]
    metrics_summary: dict[str, Any]
    trained_at_iso: str

    def predict_single(self, model_features: dict[str, Any]) -> tuple[float, float]:
        """Predict (predicted_resolution_days, sla_breach_probability) for one sample."""
        if self.model_family == "median_heuristic_baseline" or self.vectorizer is None:
            days = float(self.heuristic_baseline.predict_days([model_features])[0])
            prob = float(self.heuristic_baseline.predict_breach_proba([model_features])[0])
            return max(0.0, round(days, 3)), float(np.clip(prob, 0.01, 0.99))

        x_mat = self.vectorizer.transform([model_features])
        raw_days = float(self.regressor.predict(x_mat)[0])
        if hasattr(self.classifier, "predict_proba"):
            raw_prob = float(self.classifier.predict_proba(x_mat)[0][1])
        else:
            raw_prob = float(self.classifier.predict(x_mat)[0])
        return max(0.0, round(raw_days, 3)), round(float(np.clip(raw_prob, 0.01, 0.99)), 4)
