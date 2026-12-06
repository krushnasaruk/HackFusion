"""Unit tests for canonical complaint ID generation and validation."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta, timezone

import pytest

from app.core.errors import ValidationAppError
from app.models.ids import (
    COMPLAINT_ID_ALPHABET,
    COMPLAINT_ID_CODE_LENGTH,
    generate_complaint_id,
    is_valid_complaint_id,
    parse_complaint_id,
)

pytestmark = pytest.mark.unit


def test_generate_complaint_id_matches_canonical_format() -> None:
    complaint_id = generate_complaint_id()
    assert is_valid_complaint_id(complaint_id) is True

    parts = parse_complaint_id(complaint_id)
    assert parts.prefix == "HF"
    assert len(parts.code) == COMPLAINT_ID_CODE_LENGTH
    assert all(ch in COMPLAINT_ID_ALPHABET for ch in parts.code)


def test_generate_complaint_id_converts_timestamp_to_utc_year() -> None:
    # 2026-12-31 23:00 UTC-5 is 2027-01-01 04:00 UTC.
    est = timezone(timedelta(hours=-5))
    issued_at = datetime(2026, 12, 31, 23, 0, 0, tzinfo=est)
    complaint_id = generate_complaint_id(issued_at=issued_at)

    parts = parse_complaint_id(complaint_id)
    assert parts.year == 2027


def test_generate_complaint_id_rejects_naive_datetime() -> None:
    naive = datetime(2026, 12, 3, 12, 0, 0)
    with pytest.raises(ValidationAppError) as exc_info:
        generate_complaint_id(issued_at=naive)
    assert exc_info.value.status_code == 422
    assert exc_info.value.code == "invalid_timestamp"


def test_generated_complaint_ids_are_unique_across_batch() -> None:
    fixed = datetime(2026, 12, 3, 12, 0, 0, tzinfo=UTC)
    ids = {generate_complaint_id(issued_at=fixed) for _ in range(500)}
    assert len(ids) == 500


@pytest.mark.parametrize(
    "candidate",
    [
        "",
        "hf-2026-23456789",  # lowercase prefix
        "HF-2026-2345678",  # too short
        "HF-2026-23456789A",  # too long
        "HF-2026-03456789",  # ambiguous '0'
        "HF-2026-13456789",  # ambiguous '1'
        "HF-2026-I3456789",  # ambiguous 'I'
        "HF-2026-L3456789",  # ambiguous 'L'
        "HF-2026-O3456789",  # ambiguous 'O'
        "XX-2026-23456789",  # wrong prefix
        "HF-26-23456789",  # 2-digit year
    ],
)
def test_invalid_complaint_ids_fail_validation(candidate: str) -> None:
    assert is_valid_complaint_id(candidate) is False
    with pytest.raises(ValidationAppError) as exc_info:
        parse_complaint_id(candidate)
    assert exc_info.value.code == "invalid_complaint_id"
