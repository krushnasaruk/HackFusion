"""In-memory PolicyRepository for isolated unit tests and explicit memory mode."""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime
from uuid import UUID, uuid4

from app.core.errors import ConflictError, ValidationAppError
from app.models.master_data import PolicyVersionRecord
from app.policy.models import PolicyDecision


class InMemoryPolicyRepository:
    """Thread-safe in-memory policy version and immutable decision repository."""

    def __init__(
        self,
        *,
        default_version: str = "2026.1.0",
        confidence_threshold: float = 0.75,
        default_human_review: bool = True,
    ) -> None:
        self._lock = asyncio.Lock()
        now = datetime(2026, 12, 3, 0, 0, 0, tzinfo=UTC)
        initial = PolicyVersionRecord(
            id=uuid4(),
            version=default_version,
            configuration={
                "confidence_threshold": confidence_threshold,
                "default_human_review": default_human_review,
                "never_auto_reject": True,
                "sensitive_requires_human_review": True,
            },
            effective_at=now,
            created_at=now,
            created_by="system:default",
            is_active=True,
        )
        self._versions: dict[str, PolicyVersionRecord] = {initial.version: initial}
        self._decisions: dict[UUID, PolicyDecision] = {}

    async def get_active_policy_version(self) -> PolicyVersionRecord:
        """Return currently active policy version."""
        async with self._lock:
            for item in self._versions.values():
                if item.is_active:
                    return item
            raise ValidationAppError(
                "No active policy version configured.", code="no_policy_version"
            )

    async def get_policy_version(self, version: str) -> PolicyVersionRecord | None:
        """Fetch a policy version by exact version string."""
        cleaned = version.strip()
        async with self._lock:
            return self._versions.get(cleaned)

    async def list_policy_versions(
        self,
        *,
        limit: int = 50,
        offset: int = 0,
    ) -> tuple[PolicyVersionRecord, ...]:
        """List policy versions ordered newest first."""
        if limit < 1 or offset < 0:
            raise ValidationAppError("Pagination bounds must satisfy limit >= 1 and offset >= 0.")
        async with self._lock:
            items = sorted(
                self._versions.values(),
                key=lambda item: (item.effective_at, item.created_at),
                reverse=True,
            )
            return tuple(items[offset : offset + limit])

    async def create_policy_version(
        self,
        record: PolicyVersionRecord,
        *,
        activate: bool = True,
    ) -> PolicyVersionRecord:
        """Create a new versioned policy record without modifying historical decisions."""
        async with self._lock:
            if record.version in self._versions:
                raise ConflictError(
                    f"Policy version '{record.version}' already exists.",
                    code="policy_version_exists",
                )
            if activate:
                for key, existing in list(self._versions.items()):
                    if existing.is_active:
                        self._versions[key] = existing.model_copy(update={"is_active": False})
            stored = record.model_copy(update={"is_active": activate})
            self._versions[stored.version] = stored
            return stored

    async def save_decision(self, decision: PolicyDecision) -> None:
        """Store an immutable policy decision snapshot."""
        async with self._lock:
            self._decisions[decision.decision_id] = decision

    async def get_decision(self, decision_id: UUID) -> PolicyDecision | None:
        """Fetch an immutable policy decision snapshot by ID."""
        async with self._lock:
            return self._decisions.get(decision_id)

    async def list_decisions_for_complaint(
        self,
        complaint_id: str,
        *,
        limit: int = 50,
        offset: int = 0,
    ) -> tuple[PolicyDecision, ...]:
        """List historical decisions for a complaint ordered newest first."""
        if limit < 1 or offset < 0:
            raise ValidationAppError("Pagination bounds must satisfy limit >= 1 and offset >= 0.")
        async with self._lock:
            matches = [
                item for item in self._decisions.values() if item.complaint_id == complaint_id
            ]
            matches.sort(key=lambda item: item.created_at, reverse=True)
            return tuple(matches[offset : offset + limit])
