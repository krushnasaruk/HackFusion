"""API response schemas for the AI Operations & Neural Network Observatory."""

from __future__ import annotations

from datetime import datetime
from typing import Any

from pydantic import BaseModel, ConfigDict


class ObservatoryNodeResponse(BaseModel):
    """Real architectural component node with live telemetry aggregates."""

    model_config = ConfigDict(extra="forbid")

    component_id: str
    label: str
    component_type: str
    purpose: str
    layer: int
    provider: str | None = None
    model: str | None = None
    health: str
    execution_count: int
    error_count: int
    error_rate: float
    avg_latency_ms: float | None = None
    last_status: str | None = None
    last_executed_at: datetime | None = None
    upstream_ids: list[str]
    downstream_ids: list[str]
    config_metadata: dict[str, Any]


class ObservatoryEdgeResponse(BaseModel):
    """Directed architectural relationship between real HackFusion components."""

    model_config = ConfigDict(extra="forbid")

    edge_id: str
    source: str
    target: str
    relation_type: str
    label: str


class ObservatoryTopologyResponse(BaseModel):
    """Full live system topology, aggregate metrics, and component health."""

    model_config = ConfigDict(extra="forbid")

    nodes: list[ObservatoryNodeResponse]
    edges: list[ObservatoryEdgeResponse]
    total_executions: int
    active_executions: int
    completed_executions: int
    failed_executions: int
    total_prompt_tokens: int | None = None
    total_completion_tokens: int | None = None
    token_telemetry_available: bool
    cost_telemetry_available: bool = False
    checked_at: datetime


class ExecutionSpanResponse(BaseModel):
    """Individual component span within a correlated execution graph."""

    model_config = ConfigDict(extra="forbid")

    event_id: str
    execution_id: str
    correlation_id: str | None = None
    complaint_id: str | None = None
    span_id: str | None = None
    parent_span_id: str | None = None
    component_id: str
    component_type: str
    event_type: str
    status: str
    provider_name: str | None = None
    model_name: str | None = None
    latency_ms: float | None = None
    prompt_tokens: int | None = None
    completion_tokens: int | None = None
    total_tokens: int | None = None
    input_summary: dict[str, Any]
    output_summary: dict[str, Any]
    error_code: str | None = None
    error_detail: str | None = None
    started_at: datetime
    completed_at: datetime | None = None


class ExecutionSummaryItem(BaseModel):
    """Summary row for one correlated AI/grievance execution."""

    model_config = ConfigDict(extra="forbid")

    execution_id: str
    correlation_id: str | None = None
    complaint_id: str | None = None
    status: str
    span_count: int
    components: list[str]
    total_latency_ms: float | None = None
    total_tokens: int | None = None
    human_review_required: bool | None = None
    started_at: datetime
    completed_at: datetime | None = None


class ExecutionListResponse(BaseModel):
    """Paginated list of persisted AI execution traces."""

    model_config = ConfigDict(extra="forbid")

    items: list[ExecutionSummaryItem]
    total: int


class ExecutionDetailResponse(BaseModel):
    """Complete correlated execution trace for graph highlighting and replay."""

    model_config = ConfigDict(extra="forbid")

    execution_id: str
    correlation_id: str | None = None
    complaint_id: str | None = None
    status: str
    spans: list[ExecutionSpanResponse]
    active_edge_ids: list[str]
    participating_components: list[str]
    policy_summary: dict[str, Any] | None = None
    human_review_required: bool | None = None
    started_at: datetime
    completed_at: datetime | None = None
