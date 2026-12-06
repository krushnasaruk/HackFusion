"""Observability tracer adapters (no-op, local Langfuse-compatible traces, and optional export)."""

from __future__ import annotations

import logging
import re
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

import httpx

from app.core.logging import APP_LOGGER_NAME
from app.core.security import redact_sensitive_fields

_trace_logger = logging.getLogger(f"{APP_LOGGER_NAME}.trace")

_BLOCKED_TRACE_ATTRS: frozenset[str] = frozenset(
    {
        "description",
        "original_message",
        "raw_text",
        "body",
        "resolution_summary",
        "last_dispute_reason",
        "protected_identity_ref",
    }
)


_SENSITIVE_ERROR_PATTERNS: tuple[tuple[re.Pattern[str], str], ...] = (
    (re.compile(r"(?i)bearer\s+[A-Za-z0-9._\-]+"), "Bearer [REDACTED]"),
    (re.compile(r"(?i)postgres(?:ql)?://[^\s\"']+"), "postgresql://[REDACTED]"),
    (
        re.compile(
            r"(?i)(password|passwd|secret|token|api_key|apikey)\s*[=:]\s*[^\s,;\"']+"
        ),
        r"\1=[REDACTED]",
    ),
    (re.compile(r"\b[A-Za-z0-9._%+\-]+@[A-Za-z0-9.\-]+\.[A-Za-z]{2,}\b"), "[REDACTED_EMAIL]"),
    (re.compile(r"(?<!\w)(?:\+?\d[\d\-\s]{7,}\d)(?!\w)"), "[REDACTED_PHONE]"),
)


def sanitize_trace_attributes(attributes: Mapping[str, Any] | None) -> dict[str, Any]:
    """Redact secrets/PII and drop raw grievance narratives from trace attributes."""
    redacted = redact_sensitive_fields(attributes or {})
    for key in _BLOCKED_TRACE_ATTRS:
        redacted.pop(key, None)
    return redacted


def sanitize_error_detail(detail: str | None, *, max_length: int = 255) -> str | None:
    """Redact credentials, URLs, emails, and phones from span error details."""
    if not detail:
        return None
    cleaned = " ".join(detail.replace("\r", " ").replace("\n", " ").split())
    for pattern, replacement in _SENSITIVE_ERROR_PATTERNS:
        cleaned = pattern.sub(replacement, cleaned)
    return cleaned[:max_length]


@dataclass(frozen=True, slots=True)
class RecordedTraceEvent:
    """Single sanitized trace event retained in-memory for local debugging and tests."""

    name: str
    attributes: dict[str, Any]


class NoOpObservabilityTracer:
    """Safe no-op tracer preserving the ObservabilityTracer contract when disabled."""

    def is_enabled(self) -> bool:
        """Return False because observability tracing is not active."""
        return False

    def trace_event(
        self,
        name: str,
        *,
        attributes: Mapping[str, Any] | None = None,
    ) -> None:
        """Discard telemetry events cleanly when observability is disabled."""
        _ = (name, attributes)


class StructuredLocalTracer:
    """Local Langfuse-compatible structured trace recorder requiring zero external creds."""

    def __init__(self, *, enabled: bool = True, max_events: int = 500) -> None:
        self._enabled = enabled
        self._max_events = max_events
        self._events: list[RecordedTraceEvent] = []

    def is_enabled(self) -> bool:
        """Return configured enabled flag."""
        return self._enabled

    def trace_event(
        self,
        name: str,
        *,
        attributes: Mapping[str, Any] | None = None,
    ) -> None:
        """Record sanitized structured trace event locally without secrets or raw PII."""
        if not self._enabled:
            return
        safe_attrs = sanitize_trace_attributes(attributes)
        if len(self._events) >= self._max_events:
            self._events.pop(0)
        self._events.append(RecordedTraceEvent(name=name, attributes=safe_attrs))
        _trace_logger.info(
            "Recorded local execution trace",
            extra={"context": {"trace_event": name, **safe_attrs}},
        )

    @property
    def events(self) -> tuple[RecordedTraceEvent, ...]:
        """Return snapshot of locally recorded trace events."""
        return tuple(self._events)


class LangfuseCompatibleTracer(StructuredLocalTracer):
    """Configurable Langfuse client with mandatory PII scrubbing and non-blocking export."""

    def __init__(
        self,
        *,
        enabled: bool = True,
        langfuse_enabled: bool = False,
        langfuse_host: str | None = None,
        public_key: str | None = None,
        secret_key: str | None = None,
        max_events: int = 500,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        super().__init__(enabled=enabled or langfuse_enabled, max_events=max_events)
        self._langfuse_enabled = bool(
            langfuse_enabled and langfuse_host and public_key and secret_key
        )
        self._host = (langfuse_host or "").rstrip("/")
        self._public_key = public_key or ""
        self._secret_key = secret_key or ""
        self._max_queue_size = max(1, max_events * 2)
        self._export_queue: list[RecordedTraceEvent] = []
        self._transport = transport

    @property
    def is_external_export_configured(self) -> bool:
        """Return True only when remote Langfuse export is explicitly configured."""
        return self._langfuse_enabled

    @property
    def pending_export_count(self) -> int:
        """Return number of queued spans awaiting Langfuse flush."""
        return len(self._export_queue)

    def trace_event(
        self,
        name: str,
        *,
        attributes: Mapping[str, Any] | None = None,
    ) -> None:
        """Record locally and enqueue sanitized span for optional Langfuse batch ingestion."""
        super().trace_event(name, attributes=attributes)
        if self._langfuse_enabled and self._events:
            if len(self._export_queue) >= self._max_queue_size:
                self._export_queue.pop(0)
            self._export_queue.append(self._events[-1])

    def _requeue_failed(self, batch: list[RecordedTraceEvent]) -> None:
        combined = batch + self._export_queue
        if len(combined) > self._max_queue_size:
            combined = combined[-self._max_queue_size :]
        self._export_queue = combined

    async def flush_async(self, *, timeout_seconds: float = 5.0) -> int:
        """Export queued sanitized spans to Langfuse /api/public/ingestion when configured."""
        if not self._langfuse_enabled or not self._export_queue:
            return 0
        batch = list(self._export_queue)
        self._export_queue.clear()
        payload = {
            "batch": [
                {
                    "type": "event-create",
                    "body": {
                        "name": item.name,
                        "metadata": item.attributes,
                    },
                }
                for item in batch
            ]
        }
        url = f"{self._host}/api/public/ingestion"
        try:
            async with httpx.AsyncClient(
                timeout=timeout_seconds,
                transport=self._transport,
            ) as client:
                response = await client.post(
                    url,
                    auth=(self._public_key, self._secret_key),
                    json=payload,
                )
            if response.status_code >= 400:
                _trace_logger.warning(
                    "Langfuse batch ingestion rejected",
                    extra={"context": {"status_code": response.status_code}},
                )
                self._requeue_failed(batch)
                return 0
            return len(batch)
        except Exception as exc:
            _trace_logger.warning(
                "Langfuse batch ingestion failed safely without impacting request flow",
                extra={"context": {"error_type": type(exc).__name__}},
            )
            self._requeue_failed(batch)
            return 0
