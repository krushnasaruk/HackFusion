"""Deterministic, credential-free mock embedding provider for Phase 6 development and tests."""

from __future__ import annotations

import hashlib
import math
from collections.abc import Mapping, Sequence
from typing import Literal

from app.embeddings.providers.base import (
    EmbeddingInvalidOutputError,
    EmbeddingProviderTimeoutError,
    EmbeddingProviderUnavailableError,
)

EmbeddingFailureMode = Literal["none", "unavailable", "timeout", "wrong_dimensions", "nan_vector"]

# Dedicated low-index semantic concept axes supporting reproducible multilingual
# similarity clustering without random vectors or external weights.
_CONCEPT_GROUPS: tuple[tuple[int, float, tuple[str, ...]], ...] = (
    (
        0,
        1.4,
        (
            "water",
            "cooler",
            "drinking",
            "pipe",
            "pipeline",
            "leak",
            "leaking",
            "leakage",
            "tap",
            "tank",
            "valve",
            "supply",
            "potable",
            "पानी",
            "पाणी",
            "गळती",
        ),
    ),
    (
        4,
        1.4,
        (
            "garbage",
            "trash",
            "waste",
            "refuse",
            "smell",
            "odor",
            "odour",
            "sweeper",
            "sanitation",
            "bin",
            "uncollected",
            "कचरा",
            "सफाई",
            "स्वच्छता",
            "दुर्गंधी",
            "घाण",
        ),
    ),
    (
        8,
        1.4,
        (
            "drain",
            "drainage",
            "gutter",
            "silt",
            "stagnant",
            "culvert",
            "stormwater",
            "clogged",
            "choked",
            "logging",
        ),
    ),
    (
        12,
        1.4,
        (
            "electrical",
            "switchboard",
            "wiring",
            "spark",
            "sparking",
            "breaker",
            "circuit",
            "seeping",
            "seepage",
            "voltage",
            "fan",
            "light",
        ),
    ),
    (
        16,
        1.4,
        (
            "road",
            "pothole",
            "barricade",
            "paver",
            "traffic",
            "lane",
            "footpath",
            "streetlamp",
            "streetlight",
            "obstruction",
        ),
    ),
    (
        20,
        1.5,
        (
            "harassment",
            "ragging",
            "assault",
            "intimidation",
            "safety",
            "patrol",
            "threat",
            "abuse",
            "उत्पीड़न",
            "रैगिंग",
            "छेडछाड",
        ),
    ),
    (
        24,
        1.4,
        (
            "certificate",
            "bonafide",
            "scholarship",
            "fee",
            "receipt",
            "ledger",
            "attestation",
            "verification",
            "library",
            "exam",
            "अभिलेख",
            "प्रशासन",
        ),
    ),
    (
        28,
        0.9,
        (
            "hostel",
            "block",
            "washroom",
            "room",
            "corridor",
            "building",
            "square",
            "sector",
            "colony",
            "laboratory",
            "वसतिगृह",
            "छात्रावास",
            "ग्रंथालय",
        ),
    ),
)


def _normalize(vec: list[float]) -> tuple[float, ...]:
    norm = math.sqrt(sum(v * v for v in vec))
    if norm <= 0.0:
        # Neutral deterministic fallback along first axis so normalized unit length always holds.
        fallback = [0.0] * len(vec)
        fallback[0] = 1.0
        return tuple(fallback)
    return tuple(round(v / norm, 8) for v in vec)


class MockEmbeddingProvider:
    """Deterministic semantic + hashed trigram mock embedding generator."""

    def __init__(
        self,
        *,
        model_name: str = "mock-grievance-embedding",
        dimensions: int = 384,
        failure_mode: EmbeddingFailureMode = "none",
        fail_attempts: int = 0,
        overrides: Mapping[str, tuple[float, ...]] | None = None,
    ) -> None:
        if dimensions < 32 or dimensions > 2000:
            raise ValueError("dimensions must be between 32 and 2000.")
        self._model_name = model_name
        self._dimensions = dimensions
        self.failure_mode: EmbeddingFailureMode = failure_mode
        self.fail_attempts = fail_attempts
        self.call_count = 0
        self._overrides = dict(overrides or {})

    @property
    def provider_name(self) -> str:
        """Return 'mock' provider identifier."""
        return "mock"

    @property
    def model_name(self) -> str:
        """Return configured mock model name."""
        return self._model_name

    @property
    def dimensions(self) -> int:
        """Return configured vector dimensionality."""
        return self._dimensions

    def _maybe_fail(self) -> None:
        self.call_count += 1
        if self.call_count <= self.fail_attempts:
            if self.failure_mode == "unavailable":
                raise EmbeddingProviderUnavailableError("Simulated embedding provider outage.")
            if self.failure_mode == "timeout":
                raise EmbeddingProviderTimeoutError("Simulated embedding provider timeout.")
            if self.failure_mode == "nan_vector":
                raise EmbeddingInvalidOutputError("Simulated NaN embedding output.")

    async def generate_embedding(self, text: str) -> tuple[float, ...]:
        """Generate deterministic normalized semantic vector for a single grievance text."""
        results = await self.generate_embeddings((text,))
        return results[0]

    async def generate_embeddings(self, texts: Sequence[str]) -> tuple[tuple[float, ...], ...]:
        """Generate deterministic normalized semantic vectors for a batch of texts."""
        self._maybe_fail()
        if self.failure_mode == "wrong_dimensions" and self.call_count <= max(
            1, self.fail_attempts
        ):
            wrong_dim = self._dimensions + 16
            return tuple(tuple(0.0 for _ in range(wrong_dim)) for _ in texts)

        out: list[tuple[float, ...]] = []
        for raw_text in texts:
            cleaned = raw_text.strip()
            if not cleaned:
                raise EmbeddingInvalidOutputError("Cannot generate embedding for empty text.")
            if cleaned in self._overrides:
                override = self._overrides[cleaned]
                if len(override) != self._dimensions:
                    raise EmbeddingInvalidOutputError("Override embedding dimension mismatch.")
                out.append(override)
                continue
            out.append(self._encode_text(cleaned))
        return tuple(out)

    def _encode_text(self, text: str) -> tuple[float, ...]:
        vec = [0.0] * self._dimensions
        lower = text.lower()
        tokens = [tok.strip(".,!?:;()[]{}\"'") for tok in lower.split() if tok.strip()]

        # 1. Explicit semantic concept axes for clean domain & multilingual alignment.
        for base_idx, weight, keywords in _CONCEPT_GROUPS:
            hits = sum(1 for kw in keywords if kw in lower)
            if hits > 0:
                scale = weight * min(2.2, 1.0 + 0.35 * (hits - 1))
                for offset in range(4):
                    if base_idx + offset < self._dimensions:
                        vec[base_idx + offset] += scale * (1.0 - 0.1 * offset)

        # 2. Signed lexical & character 3-gram hashing into residual dims [32..dimensions-1].
        residual_start = 32
        residual_span = max(1, self._dimensions - residual_start)
        features = list(tokens)
        padded = f" {lower} "
        for idx in range(max(0, len(padded) - 2)):
            features.append(padded[idx : idx + 3])

        for feat in features:
            digest = hashlib.blake2b(feat.encode("utf-8"), digest_size=8).digest()
            bucket = int.from_bytes(digest[:4], "big") % residual_span
            sign = 1.0 if (digest[4] & 1) == 0 else -1.0
            vec[residual_start + bucket] += 0.22 * sign

        return _normalize(vec)
