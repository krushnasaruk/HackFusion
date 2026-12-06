"""Clock abstraction for deterministic time handling in services and tests."""

from __future__ import annotations

from datetime import datetime
from typing import Protocol


class Clock(Protocol):
    """Protocol providing current UTC timestamps."""

    def now_utc(self) -> datetime:
        """Return the current timezone-aware UTC datetime."""
        ...
