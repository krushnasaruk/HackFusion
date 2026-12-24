"""Domain records for persisted AI execution telemetry and topology nodes."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from typing import Any, Literal
from uuid import UUID, uuid4

# The only values the ai_execution_traces check constraint accepts.
SpanStatus = Literal["running", "completed", "failed", "skipped", "awaiting_human"]


@dataclass(frozen=True, slots=True)
class TelemetryEventRecord:
    """Sanitized persisted execution span for AI/policy/workflow observability."""

    execution_id: str
    component_id: str
    component_type: str
    event_type: str
    status: SpanStatus
    started_at: datetime
    created_at: datetime
    event_id: UUID = field(default_factory=uuid4)
    correlation_id: str | None = None
    complaint_id: str | None = None
    span_id: str | None = None
    parent_span_id: str | None = None
    provider_name: str | None = None
    model_name: str | None = None
    latency_ms: float | None = None
    prompt_tokens: int | None = None
    completion_tokens: int | None = None
    total_tokens: int | None = None
    input_summary: dict[str, Any] = field(default_factory=dict)
    output_summary: dict[str, Any] = field(default_factory=dict)
    error_code: str | None = None
    error_detail: str | None = None
    completed_at: datetime | None = None
