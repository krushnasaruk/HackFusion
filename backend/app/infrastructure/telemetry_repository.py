"""In-memory and PostgreSQL telemetry repositories for AI Observatory."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import replace
from typing import Any

from sqlalchemy import asc, desc, insert, select

from app.database.engine import DatabaseManager
from app.database.tables import ai_execution_traces_table
from app.infrastructure.observability import sanitize_error_detail, sanitize_trace_attributes
from app.models.observability import TelemetryEventRecord


def _sanitize_record(ev: TelemetryEventRecord) -> TelemetryEventRecord:
    return replace(
        ev,
        input_summary=sanitize_trace_attributes(ev.input_summary),
        output_summary=sanitize_trace_attributes(ev.output_summary),
        error_detail=sanitize_error_detail(ev.error_detail),
    )


class InMemoryTelemetryRepository:
    """Thread-safe in-memory telemetry store for TEST and memory modes."""

    def __init__(self, *, max_events: int = 2000) -> None:
        self._max_events = max_events
        self._events: list[TelemetryEventRecord] = []

    async def record_events(self, events: Sequence[TelemetryEventRecord]) -> None:
        """Append sanitized spans, capping total retained history."""
        for ev in events:
            if len(self._events) >= self._max_events:
                self._events.pop(0)
            self._events.append(_sanitize_record(ev))

    async def list_recent_events(
        self,
        *,
        limit: int = 500,
        complaint_id: str | None = None,
    ) -> tuple[TelemetryEventRecord, ...]:
        """Return recent spans newest-first."""
        filtered = [
            ev
            for ev in reversed(self._events)
            if complaint_id is None or ev.complaint_id == complaint_id
        ]
        return tuple(filtered[:limit])

    async def get_execution_events(
        self,
        execution_id: str,
    ) -> tuple[TelemetryEventRecord, ...]:
        """Return chronological spans for one execution_id."""
        matched = [ev for ev in self._events if ev.execution_id == execution_id]
        matched.sort(key=lambda item: item.started_at)
        return tuple(matched)


class PostgreSQLTelemetryRepository:
    """Durable PostgreSQL implementation backed by ai_execution_traces."""

    def __init__(self, db_manager: DatabaseManager) -> None:
        self._db = db_manager

    @staticmethod
    def _row_to_record(row: Any) -> TelemetryEventRecord:
        return TelemetryEventRecord(
            event_id=row["event_id"],
            execution_id=row["execution_id"],
            correlation_id=row["correlation_id"],
            complaint_id=row["complaint_id"],
            span_id=row["span_id"],
            parent_span_id=row["parent_span_id"],
            component_id=row["component_id"],
            component_type=row["component_type"],
            event_type=row["event_type"],
            status=row["status"],
            provider_name=row["provider_name"],
            model_name=row["model_name"],
            latency_ms=row["latency_ms"],
            prompt_tokens=row["prompt_tokens"],
            completion_tokens=row["completion_tokens"],
            total_tokens=row["total_tokens"],
            input_summary=dict(row["input_summary"] or {}),
            output_summary=dict(row["output_summary"] or {}),
            error_code=row["error_code"],
            error_detail=row["error_detail"],
            started_at=row["started_at"],
            completed_at=row["completed_at"],
            created_at=row["created_at"],
        )

    async def record_events(self, events: Sequence[TelemetryEventRecord]) -> None:
        """Insert sanitized spans atomically into ai_execution_traces."""
        if not events:
            return
        rows = [
            {
                "event_id": safe.event_id,
                "execution_id": safe.execution_id,
                "correlation_id": safe.correlation_id,
                "complaint_id": safe.complaint_id,
                "span_id": safe.span_id,
                "parent_span_id": safe.parent_span_id,
                "component_id": safe.component_id,
                "component_type": safe.component_type,
                "event_type": safe.event_type,
                "status": safe.status,
                "provider_name": safe.provider_name,
                "model_name": safe.model_name,
                "latency_ms": safe.latency_ms,
                "prompt_tokens": safe.prompt_tokens,
                "completion_tokens": safe.completion_tokens,
                "total_tokens": safe.total_tokens,
                "input_summary": safe.input_summary,
                "output_summary": safe.output_summary,
                "error_code": safe.error_code,
                "error_detail": safe.error_detail,
                "started_at": safe.started_at,
                "completed_at": safe.completed_at,
                "created_at": safe.created_at,
            }
            for safe in (_sanitize_record(ev) for ev in events)
        ]
        async with self._db.session_scope() as (session, _):
            await session.execute(insert(ai_execution_traces_table), rows)

    async def list_recent_events(
        self,
        *,
        limit: int = 500,
        complaint_id: str | None = None,
    ) -> tuple[TelemetryEventRecord, ...]:
        """Query recent telemetry spans ordered newest-first."""
        stmt = select(ai_execution_traces_table)
        if complaint_id is not None:
            stmt = stmt.where(ai_execution_traces_table.c.complaint_id == complaint_id)
        stmt = stmt.order_by(desc(ai_execution_traces_table.c.created_at)).limit(limit)
        async with self._db.session_scope() as (session, _):
            rows = (await session.execute(stmt)).mappings().all()
        return tuple(self._row_to_record(r) for r in rows)

    async def get_execution_events(
        self,
        execution_id: str,
    ) -> tuple[TelemetryEventRecord, ...]:
        """Query all spans for one execution ordered chronologically."""
        stmt = (
            select(ai_execution_traces_table)
            .where(ai_execution_traces_table.c.execution_id == execution_id)
            .order_by(asc(ai_execution_traces_table.c.started_at))
        )
        async with self._db.session_scope() as (session, _):
            rows = (await session.execute(stmt)).mappings().all()
        return tuple(self._row_to_record(r) for r in rows)
