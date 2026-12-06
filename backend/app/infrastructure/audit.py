"""In-memory audit sink adapter for Phase 1 verification and tests."""

from __future__ import annotations

import asyncio

from app.infrastructure.postgres_repositories import _sanitize_audit_metadata
from app.models.audit import AuditEntry


class InMemoryAuditSink:
    """Concurrency-safe in-memory AuditSink implementation."""

    def __init__(self) -> None:
        self._entries: list[AuditEntry] = []
        self._lock = asyncio.Lock()

    async def record(self, entry: AuditEntry) -> None:
        """Append a sanitized AuditEntry to memory."""
        sanitized = entry.model_copy(update={"metadata": _sanitize_audit_metadata(entry.metadata)})
        async with self._lock:
            self._entries.append(sanitized)

    async def list_entries(self, *, complaint_id: str | None = None) -> tuple[AuditEntry, ...]:
        """Return an immutable snapshot of stored entries."""
        async with self._lock:
            if complaint_id is None:
                return tuple(self._entries)
            return tuple(entry for entry in self._entries if entry.complaint_id == complaint_id)
