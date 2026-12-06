"""Unit tests for AuditEntry contracts and InMemoryAuditSink."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta, timezone

import pytest
from pydantic import ValidationError

from app.infrastructure.audit import InMemoryAuditSink
from app.models.audit import AuditEntry
from app.models.enums import ActorType
from app.models.ids import generate_complaint_id

pytestmark = pytest.mark.unit


def test_user_audit_entry_normalizes_timestamp_to_utc() -> None:
    ist = timezone(timedelta(hours=5, minutes=30))
    local_time = datetime(2026, 12, 3, 18, 30, 0, tzinfo=ist)
    complaint_id = generate_complaint_id()

    entry = AuditEntry(
        complaint_id=complaint_id,
        actor_type=ActorType.USER,
        actor_id="student_42",
        action="complaint_submitted",
        timestamp=local_time,
        request_id="req-123",
    )
    assert entry.timestamp == datetime(2026, 12, 3, 13, 0, 0, tzinfo=UTC)
    assert entry.complaint_id == complaint_id


def test_ai_system_audit_entry_requires_component_and_reason() -> None:
    valid_ai = AuditEntry(
        complaint_id=generate_complaint_id(),
        actor_type=ActorType.AI_SYSTEM,
        actor_id="ai_system",
        action="complaint_categorized",
        component_id="triage-classifier-v1",
        confidence=0.92,
        reason="Matched hostel maintenance category cues.",
    )
    assert valid_ai.confidence == 0.92

    with pytest.raises(ValidationError, match="component_id"):
        AuditEntry(
            actor_type=ActorType.AI_SYSTEM,
            actor_id="ai_system",
            action="complaint_categorized",
            reason="Categorized without model ID.",
        )

    with pytest.raises(ValidationError, match="reason"):
        AuditEntry(
            actor_type=ActorType.AI_SYSTEM,
            actor_id="ai_system",
            action="complaint_categorized",
            component_id="triage-classifier-v1",
            reason="   ",
        )


def test_audit_entry_rejects_invalid_confidence_naive_time_and_bad_complaint_id() -> None:
    with pytest.raises(ValidationError):
        AuditEntry(
            actor_type=ActorType.AI_SYSTEM,
            actor_id="ai_system",
            action="score",
            component_id="model-x",
            reason="invalid high confidence",
            confidence=1.2,
        )

    with pytest.raises(ValidationError):
        AuditEntry(
            actor_type=ActorType.AI_SYSTEM,
            actor_id="ai_system",
            action="score",
            component_id="model-x",
            reason="nan confidence",
            confidence=float("nan"),
        )

    with pytest.raises(ValidationError, match="timezone-aware"):
        AuditEntry(
            actor_type=ActorType.SYSTEM,
            actor_id="scheduler",
            action="boot",
            timestamp=datetime(2026, 12, 3, 12, 0, 0),
        )

    with pytest.raises(ValidationError, match="HF-YYYY-XXXXXXXX"):
        AuditEntry(
            complaint_id="BAD-ID",
            actor_type=ActorType.SYSTEM,
            actor_id="scheduler",
            action="check",
        )


async def test_in_memory_audit_sink_records_and_filters() -> None:
    sink = InMemoryAuditSink()
    cid_one = generate_complaint_id()
    cid_two = generate_complaint_id()

    entry_one = AuditEntry(
        complaint_id=cid_one,
        actor_type=ActorType.USER,
        actor_id="user_1",
        action="created",
    )
    entry_two = AuditEntry(
        complaint_id=cid_two,
        actor_type=ActorType.AI_SYSTEM,
        actor_id="ai_system",
        action="flagged_sensitive",
        component_id="sensitivity-guard-v1",
        confidence=0.87,
        reason="Safety escalation cue detected.",
    )

    await sink.record(entry_one)
    await sink.record(entry_two)

    all_entries = await sink.list_entries()
    assert len(all_entries) == 2

    filtered = await sink.list_entries(complaint_id=cid_two)
    assert filtered == (entry_two,)
