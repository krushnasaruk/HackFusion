"""Configurable non-authoritative sentiment analysis for staff triage visibility."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from typing import ClassVar

from app.core.config import Settings
from app.interfaces.clock import Clock
from app.models.enums import SentimentLabel


@dataclass(frozen=True, slots=True)
class SentimentAnalysisResult:
    """Advisory sentiment classification metadata (staff-only, never overrides policy)."""

    label: SentimentLabel
    confidence: float
    provider: str
    analyzed_at: datetime


class SentimentAnalyzer:
    """Lightweight multilingual sentiment classifier supporting EN/HI/MR cues."""

    _URGENT_KEYWORDS: ClassVar[tuple[str, ...]] = (
        "emergency",
        "urgent",
        "immediately",
        "harassment",
        "assault",
        "threat",
        "unsafe",
        "danger",
        "fire",
        "shock",
        "short circuit",
        "bleeding",
        "injury",
        "critical",
        "bullying",
        "ragging",
        "आपात",
        "खतरा",
        "धमकी",
        "असुरक्षित",
        "तात्काळ",
        "धोका",
    )

    _NEGATIVE_KEYWORDS: ClassVar[tuple[str, ...]] = (
        "broken",
        "leak",
        "leaking",
        "not working",
        "failed",
        "failing",
        "problem",
        "issue",
        "dirty",
        "delay",
        "delayed",
        "missing",
        "poor",
        "bad",
        "outage",
        "no water",
        "no electricity",
        "damaged",
        "unclean",
        "complaint",
        "नहीं आ रहा",
        "खराब",
        "बंद",
        "समस्या",
        "त्रास",
        "नाहीये",
        "बंद आहे",
    )

    _POSITIVE_KEYWORDS: ClassVar[tuple[str, ...]] = (
        "thank",
        "thanks",
        "appreciate",
        "helpful",
        "resolved",
        "great",
        "good",
        "satisfied",
        "धन्यवाद",
        "आभार",
    )

    def __init__(self, *, settings: Settings, clock: Clock) -> None:
        self._settings = settings
        self._clock = clock

    def analyze(self, text: str) -> SentimentAnalysisResult | None:
        """Classify grievance text into SentimentLabel with calibrated confidence."""
        if not self._settings.sentiment_enabled:
            return None
        cleaned = text.strip().lower()
        now = self._clock.now_utc()
        provider = self._settings.sentiment_provider or "heuristic_multilingual"
        if not cleaned:
            return SentimentAnalysisResult(
                label=SentimentLabel.NEUTRAL,
                confidence=0.5,
                provider=provider,
                analyzed_at=now,
            )

        urgent_hits = sum(1 for kw in self._URGENT_KEYWORDS if kw in cleaned)
        if urgent_hits > 0:
            conf = min(0.95, 0.78 + 0.05 * urgent_hits)
            return SentimentAnalysisResult(
                label=SentimentLabel.URGENT_DISTRESSED,
                confidence=round(conf, 2),
                provider=provider,
                analyzed_at=now,
            )

        neg_hits = sum(1 for kw in self._NEGATIVE_KEYWORDS if kw in cleaned)
        pos_hits = sum(1 for kw in self._POSITIVE_KEYWORDS if kw in cleaned)

        if neg_hits > pos_hits:
            conf = min(0.92, 0.70 + 0.05 * neg_hits)
            return SentimentAnalysisResult(
                label=SentimentLabel.NEGATIVE,
                confidence=round(conf, 2),
                provider=provider,
                analyzed_at=now,
            )
        if pos_hits > neg_hits:
            conf = min(0.90, 0.70 + 0.05 * pos_hits)
            return SentimentAnalysisResult(
                label=SentimentLabel.POSITIVE,
                confidence=round(conf, 2),
                provider=provider,
                analyzed_at=now,
            )

        return SentimentAnalysisResult(
            label=SentimentLabel.NEUTRAL,
            confidence=0.55,
            provider=provider,
            analyzed_at=now,
        )
