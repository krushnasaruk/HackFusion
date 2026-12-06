"""Persistence protocol for versioned policy configurations and immutable decisions."""

from __future__ import annotations

from typing import Protocol
from uuid import UUID

from app.models.master_data import PolicyVersionRecord
from app.policy.models import PolicyDecision


class PolicyRepository(Protocol):
    """Protocol abstracting policy version management and decision history persistence."""

    async def get_active_policy_version(self) -> PolicyVersionRecord:
        """Return currently active policy version configuration."""
        ...

    async def get_policy_version(self, version: str) -> PolicyVersionRecord | None:
        """Fetch a specific policy version by string identifier."""
        ...

    async def list_policy_versions(
        self,
        *,
        limit: int = 50,
        offset: int = 0,
    ) -> tuple[PolicyVersionRecord, ...]:
        """List recorded policy versions ordered newest first."""
        ...

    async def create_policy_version(
        self,
        record: PolicyVersionRecord,
        *,
        activate: bool = True,
    ) -> PolicyVersionRecord:
        """Persist a new policy version and optionally promote it to active."""
        ...

    async def save_decision(self, decision: PolicyDecision) -> None:
        """Persist an immutable policy evaluation decision."""
        ...

    async def get_decision(self, decision_id: UUID) -> PolicyDecision | None:
        """Retrieve a historical policy decision by UUID."""
        ...

    async def list_decisions_for_complaint(
        self,
        complaint_id: str,
        *,
        limit: int = 50,
        offset: int = 0,
    ) -> tuple[PolicyDecision, ...]:
        """List historical decisions associated with a canonical complaint ID."""
        ...
