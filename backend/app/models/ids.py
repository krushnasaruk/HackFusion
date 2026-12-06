"""Canonical Complaint ID generation and validation utilities.

All submission channels (Telegram, WhatsApp, Web, API) must share one unified
complaint ID format so every student grievance retains a unique, traceable ID.
"""

from __future__ import annotations

import re
import secrets
from dataclasses import dataclass
from datetime import UTC, datetime

from app.core.errors import ValidationAppError

COMPLAINT_ID_PREFIX = "HF"
COMPLAINT_ID_CODE_LENGTH = 8
# Unambiguous uppercase alphanumeric alphabet (omits 0, 1, I, L, O) to avoid
# manual transcription errors across messaging channels and dashboards.
COMPLAINT_ID_ALPHABET = "23456789ABCDEFGHJKMNPQRSTUVWXYZ"
COMPLAINT_ID_FORMAT_SPEC = "HF-YYYY-XXXXXXXX"
_COMPLAINT_ID_PATTERN = re.compile(
    rf"^{COMPLAINT_ID_PREFIX}-([0-9]{{4}})-([{COMPLAINT_ID_ALPHABET}]{{{COMPLAINT_ID_CODE_LENGTH}}})$"
)


@dataclass(frozen=True, slots=True)
class ComplaintIdParts:
    """Structured components extracted from a canonical complaint ID."""

    prefix: str
    year: int
    code: str


def generate_complaint_id(issued_at: datetime | None = None) -> str:
    """Generate a collision-resistant canonical complaint ID (e.g. HF-2026-K9M3P7QW)."""
    if issued_at is None:
        year = datetime.now(UTC).year
    elif issued_at.tzinfo is None:
        raise ValidationAppError(
            "issued_at timestamp must be timezone-aware.",
            code="invalid_timestamp",
        )
    else:
        year = issued_at.astimezone(UTC).year

    code = "".join(secrets.choice(COMPLAINT_ID_ALPHABET) for _ in range(COMPLAINT_ID_CODE_LENGTH))
    return f"{COMPLAINT_ID_PREFIX}-{year:04d}-{code}"


def is_valid_complaint_id(complaint_id: str) -> bool:
    """Return True if complaint_id strictly matches the canonical format."""
    if not isinstance(complaint_id, str):
        return False
    return _COMPLAINT_ID_PATTERN.fullmatch(complaint_id) is not None


def parse_complaint_id(complaint_id: str) -> ComplaintIdParts:
    """Parse and validate a canonical complaint ID into structured parts."""
    match = _COMPLAINT_ID_PATTERN.fullmatch(complaint_id)
    if match is None:
        raise ValidationAppError(
            f"Invalid complaint ID format. Expected {COMPLAINT_ID_FORMAT_SPEC}.",
            code="invalid_complaint_id",
        )
    year_str, code = match.groups()
    return ComplaintIdParts(prefix=COMPLAINT_ID_PREFIX, year=int(year_str), code=code)
