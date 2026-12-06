"""Checksum-verified artifact loader and fail-safe model registry."""

from __future__ import annotations

import hashlib
import json
import logging
from pathlib import Path

import joblib

from app.core.errors import ServiceUnavailableError
from app.core.logging import APP_LOGGER_NAME
from app.prediction.training.bundle import PredictionModelBundle

_registry_logger = logging.getLogger(f"{APP_LOGGER_NAME}.prediction.registry")


def _sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        while chunk := handle.read(65536):
            digest.update(chunk)
    return digest.hexdigest()


class ModelArtifactRegistry:
    """Safely loads SHA-256-verified SLA model artifacts with explicit unavailability errors."""

    def __init__(
        self,
        artifacts_dir: Path,
        active_version: str,
        *,
        pinned_checksum_sha256: str | None = None,
    ) -> None:
        self._base_dir = artifacts_dir.resolve()
        self._active_version = active_version.strip()
        self._pinned_checksum = (
            pinned_checksum_sha256.strip().lower()
            if pinned_checksum_sha256 and pinned_checksum_sha256.strip()
            else None
        )
        self._cached_bundle: PredictionModelBundle | None = None
        self._cached_version: str | None = None

    @property
    def active_version(self) -> str:
        """Configured active SLA model version."""
        return self._active_version

    def set_in_memory_bundle(self, bundle: PredictionModelBundle) -> None:
        """Register an active bundle directly in memory (used in isolated tests or fresh runs)."""
        self._cached_bundle = bundle
        self._cached_version = bundle.model_version
        self._active_version = bundle.model_version

    def load_active_bundle(self) -> PredictionModelBundle:
        """Load and checksum-verify the configured model artifact or fail closed."""
        if self._cached_bundle is not None and self._cached_version == self._active_version:
            return self._cached_bundle

        version_dir = (self._base_dir / self._active_version).resolve()
        if not version_dir.is_relative_to(self._base_dir):
            raise ServiceUnavailableError(
                "Configured model version path escapes artifact directory.",
                code="prediction_model_unavailable",
            )

        manifest_path = version_dir / "manifest.json"
        if not manifest_path.exists():
            raise ServiceUnavailableError(
                f"SLA prediction model artifact '{self._active_version}' is unavailable.",
                code="prediction_model_unavailable",
            )

        try:
            manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
            bundle_filename = str(manifest.get("bundle_filename", "model_bundle.joblib"))
            bundle_path = (version_dir / bundle_filename).resolve()
            if not bundle_path.is_relative_to(version_dir) or not bundle_path.exists():
                raise ServiceUnavailableError(
                    "SLA model bundle binary is missing.",
                    code="prediction_model_unavailable",
                )
            expected_hash = str(manifest.get("artifact_checksum_sha256", "")).strip().lower()
            actual_hash = _sha256_file(bundle_path).lower()
            if not expected_hash or actual_hash != expected_hash:
                _registry_logger.error(
                    "Prediction artifact checksum mismatch",
                    extra={"context": {"model_version": self._active_version}},
                )
                raise ServiceUnavailableError(
                    "SLA prediction model failed integrity checksum verification.",
                    code="prediction_model_corrupted",
                )
            if self._pinned_checksum is not None and actual_hash != self._pinned_checksum:
                _registry_logger.error(
                    "Prediction artifact checksum does not match configured pin",
                    extra={"context": {"model_version": self._active_version}},
                )
                raise ServiceUnavailableError(
                    "SLA prediction model failed pinned checksum verification.",
                    code="prediction_model_checksum_mismatch",
                )
            loaded = joblib.load(bundle_path)
            if not isinstance(loaded, PredictionModelBundle):
                raise ServiceUnavailableError(
                    "Loaded SLA artifact does not match PredictionModelBundle schema.",
                    code="prediction_model_invalid",
                )
            self._cached_bundle = loaded
            self._cached_version = loaded.model_version
            return loaded
        except ServiceUnavailableError:
            raise
        except Exception as exc:
            _registry_logger.error(
                "Failed loading prediction model artifact",
                extra={"context": {"error_type": type(exc).__name__}},
            )
            raise ServiceUnavailableError(
                "SLA prediction model artifact could not be loaded.",
                code="prediction_model_unavailable",
            ) from exc
