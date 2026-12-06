"""Unit tests for the shared ComplaintService, repository idempotency, and API."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

import pytest
from fastapi.testclient import TestClient
from pydantic import ValidationError

from app.core.config import Settings
from app.core.errors import ValidationAppError
from app.core.security import ActorContext
from app.infrastructure.audit import InMemoryAuditSink
from app.infrastructure.complaint_repository import InMemoryComplaintRepository
from app.main import create_app
from app.models.complaint import ComplaintRecord
from app.models.enums import Channel, ComplaintStatus, Language, Role, UrgencyLevel
from app.models.ids import is_valid_complaint_id
from app.schemas.complaint import ComplaintCreateRequest
from app.services.complaint_service import ComplaintService
from tests.conftest import FixedClock, StubAuthVerifier, make_test_container

pytestmark = pytest.mark.unit


def _make_service(
    *,
    custom_categories: list[dict[str, Any]] | None = None,
) -> tuple[ComplaintService, InMemoryAuditSink]:
    clock = FixedClock()
    settings = Settings.for_testing(complaint_categories=custom_categories)
    repo = InMemoryComplaintRepository()
    audit_sink = InMemoryAuditSink()
    service = ComplaintService(
        repository=repo,
        audit_sink=audit_sink,
        clock=clock,
        settings=settings,
    )
    return service, audit_sink


def test_complaint_record_enforces_confirmation_invariant() -> None:
    now = datetime(2026, 12, 3, 12, 0, 0, tzinfo=UTC)
    with pytest.raises(ValidationError, match="explicit submitter confirmation"):
        ComplaintRecord(
            complaint_id="HF-2026-23456789",
            originating_channel=Channel.TELEGRAM,
            channel_user_ref="999",
            language=Language.EN,
            category_code="academic_support",
            category_label="Academic & Classes",
            description="Valid description text here",
            location="Building A",
            urgency=UrgencyLevel.NORMAL,
            confirmed_by_submitter=False,
            created_at=now,
            updated_at=now,
        )


async def test_service_creates_complaint_with_unique_id_channel_and_audit() -> None:
    service, audit_sink = _make_service()
    request = ComplaintCreateRequest(
        originating_channel=Channel.TELEGRAM,
        channel_user_ref="777888999",
        language=Language.MR,
        category_code="facilities_maintenance",
        description="Classroom fans are not working in Block B.",
        location="Block B, Room 104",
        urgency=UrgencyLevel.HIGH,
        confirmed_by_submitter=True,
        idempotency_key="idem-1",
    )

    record = await service.create_complaint(request, request_id="req-1")
    assert is_valid_complaint_id(record.complaint_id)
    assert record.originating_channel == Channel.TELEGRAM
    assert record.channel_user_ref == "777888999"
    assert record.channel_identity_verified is False
    assert record.language == Language.MR
    assert record.status == ComplaintStatus.AWAITING_REVIEW
    assert record.urgency == UrgencyLevel.HIGH

    entries = await audit_sink.list_entries(complaint_id=record.complaint_id)
    assert len(entries) == 1
    assert entries[0].action == "complaint_submitted"
    assert "777888999" not in entries[0].actor_id
    assert "8999" in entries[0].actor_id


async def test_service_rejects_unconfirmed_submission() -> None:
    service, _ = _make_service()
    unconfirmed = ComplaintCreateRequest(
        originating_channel=Channel.TELEGRAM,
        channel_user_ref="555",
        language=Language.EN,
        category_code="other_general",
        description="Unconfirmed submission attempt.",
        location="Library",
        urgency=UrgencyLevel.LOW,
        confirmed_by_submitter=False,
    )
    with pytest.raises(ValidationAppError, match="confirmation is required"):
        await service.create_complaint(unconfirmed)


async def test_service_enforces_idempotency_and_custom_categories() -> None:
    custom = [
        {
            "code": "custom_it",
            "labels": {
                Language.EN: "IT Support",
                Language.HI: "आईटी सहायता",
                Language.MR: "आयटी सहाय्य",
            },
        }
    ]
    service, audit_sink = _make_service(custom_categories=custom)
    req = ComplaintCreateRequest(
        originating_channel=Channel.TELEGRAM,
        channel_user_ref="444",
        language=Language.EN,
        category_code="custom_it",
        description="Wi-Fi router offline in laboratory.",
        location="Laboratory 1",
        urgency=UrgencyLevel.NORMAL,
        confirmed_by_submitter=True,
        idempotency_key="tap-once",
    )

    first = await service.create_complaint(req)
    second = await service.create_complaint(req)

    assert first.complaint_id == second.complaint_id
    assert first.category_label == "IT Support"
    assert len(await audit_sink.list_entries()) == 1


def test_complaints_http_api_enforces_rbac_and_ownership(
    test_settings: Settings,
    fixed_clock: FixedClock,
) -> None:
    verifier = StubAuthVerifier(
        {
            "stu-1": ActorContext(actor_id="stu-1", role=Role.STUDENT),
            "stu-2": ActorContext(actor_id="stu-2", role=Role.STUDENT),
        }
    )
    container = make_test_container(
        test_settings,
        clock=fixed_clock,
        auth_verifier=verifier,
    )
    app = create_app(settings=test_settings, container=container)

    with TestClient(app) as client:
        # Unauthenticated fails closed
        unauth = client.post(
            "/api/v1/complaints",
            json={
                "originating_channel": "web",
                "channel_user_ref": "stu-1",
                "language": "en",
                "category_code": "other_general",
                "description": "Unauthenticated test attempt.",
                "location": "Library",
                "urgency": "low",
                "confirmed_by_submitter": True,
            },
        )
        assert unauth.status_code == 401

        # Authenticated student creates complaint
        created = client.post(
            "/api/v1/complaints",
            headers={"Authorization": "Bearer stu-1"},
            json={
                "originating_channel": "web",
                "channel_user_ref": "stu-1",
                "language": "en",
                "category_code": "other_general",
                "description": "Library drinking water dispenser is empty.",
                "location": "Library",
                "urgency": "normal",
                "confirmed_by_submitter": True,
            },
        )
        assert created.status_code == 201
        cid = created.json()["complaint_id"]

        # Other student denied access
        denied = client.get(
            f"/api/v1/complaints/{cid}?originating_channel=web",
            headers={"Authorization": "Bearer stu-2"},
        )
        assert denied.status_code == 403
