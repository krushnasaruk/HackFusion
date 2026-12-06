"""System clock adapter."""

from __future__ import annotations

from datetime import UTC, datetime


class SystemClock:
    """Default clock implementation backed by UTC system time."""

    def now_utc(self) -> datetime:
        """Return the current timezone-aware UTC datetime."""
        return datetime.now(UTC)
