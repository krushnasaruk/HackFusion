"""Authentication verifier protocol for pluggable identity backends."""

from __future__ import annotations

from typing import Protocol

from app.core.security import ActorContext


class AuthVerifier(Protocol):
    """Protocol for validating bearer credentials and resolving actor context."""

    async def authenticate(self, authorization_header: str | None) -> ActorContext | None:
        """Verify an authorization header and return ActorContext, or None if unauthenticated."""
        ...
