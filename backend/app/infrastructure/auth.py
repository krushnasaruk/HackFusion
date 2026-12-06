"""Authentication adapters for fail-closed and signed-token RBAC verification."""

from __future__ import annotations

from typing import TYPE_CHECKING

from app.core.security import ActorContext, verify_signed_token

if TYPE_CHECKING:
    from app.core.config import Settings
    from app.interfaces.clock import Clock


class FailClosedAuthVerifier:
    """Default AuthVerifier rejecting unconfigured authentication attempts."""

    async def authenticate(self, authorization_header: str | None) -> ActorContext | None:
        """Return None so protected endpoints fail closed unless configured."""
        _ = authorization_header
        return None


class SignedTokenAuthVerifier:
    """Stateless HS256 JWT verifier extracting validated ActorContext claims."""

    def __init__(
        self,
        *,
        signing_secret: str,
        issuer: str,
        clock: Clock | None = None,
    ) -> None:
        self._signing_secret = signing_secret
        self._issuer = issuer
        self._clock = clock

    async def authenticate(self, authorization_header: str | None) -> ActorContext | None:
        """Verify Bearer HS256 token and return ActorContext, or None on any failure."""
        if not authorization_header:
            return None
        prefix = "Bearer "
        if not authorization_header.startswith(prefix):
            return None
        raw_token = authorization_header[len(prefix) :].strip()
        if not raw_token:
            return None
        now = self._clock.now_utc() if self._clock is not None else None
        return verify_signed_token(
            raw_token,
            signing_secret=self._signing_secret,
            expected_issuer=self._issuer,
            now=now,
        )


def build_auth_verifier(
    settings: Settings,
    *,
    clock: Clock | None = None,
) -> FailClosedAuthVerifier | SignedTokenAuthVerifier:
    """Construct the active AuthVerifier from Settings, failing closed by default."""
    if settings.auth_signing_secret is not None:
        secret = settings.auth_signing_secret.get_secret_value().strip()
        if secret:
            return SignedTokenAuthVerifier(
                signing_secret=secret,
                issuer=settings.auth_issuer,
                clock=clock,
            )
    return FailClosedAuthVerifier()
