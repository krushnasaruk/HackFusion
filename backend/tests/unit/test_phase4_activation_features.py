"""Unit tests for Phase 1-5 activation: webhooks, synthetic CSVs, STT, sentiment, auto-res."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient
from pydantic import SecretStr

from app.ai.sentiment import SentimentAnalyzer
from app.ai.stt import MockSpeechToTextProvider, validate_audio_upload
from app.api.container import build_default_container
from app.channels.telegram.adapter import (
    IncomingTelegramEventType,
    TelegramBotAdapter,
    normalize_ptb_update,
)
from app.core.config import Settings
from app.core.errors import ValidationAppError
from app.core.security import create_signed_token
from app.infrastructure.master_data_repository import InMemoryMasterDataRepository
from app.main import create_app
from app.models.enums import (
    Channel,
    ComplaintStatus,
    Environment,
    Language,
    Role,
    SentimentLabel,
    UrgencyLevel,
    WebhookDispatchStatus,
)
from app.models.master_data import DepartmentRecord
from app.notifications.webhook_dispatcher import (
    DepartmentWebhookDispatcher,
    InMemoryDepartmentWebhookDeliveryRepository,
    WebhookDestinationError,
    validate_webhook_destination,
)
from app.schemas.complaint import ComplaintCreateRequest, ComplaintResponse
from app.schemas.master_data import MasterDataImportRequest
from app.schemas.phase8 import StaffComplaintDetailResponse, StaffComplaintListItemResponse
from app.worker import run_worker_iteration

REPO_ROOT = Path(__file__).resolve().parents[3]


class _AdvancingClock:
    def __init__(self, start: datetime) -> None:
        self._now = start

    def now_utc(self) -> datetime:
        return self._now

    def advance(self, seconds: int) -> None:
        self._now = self._now + timedelta(seconds=seconds)


def _test_settings(**overrides: Any) -> Settings:
    base: dict[str, Any] = {
        "environment": Environment.TEST,
        "persistence_backend": "memory",
        "auth_signing_secret": SecretStr("test-secret-key-at-least-32-chars-long!"),
        "telegram_webhook_secret": SecretStr("tg-webhook-secret-12345"),
        "department_webhook_enabled": True,
        "department_webhook_allow_test_local": True,
        "department_webhook_max_retries": 3,
    }
    base.update(overrides)
    return Settings(**base)


def test_ssrf_guard_blocks_private_loopback_and_dns_rebinding() -> None:
    with pytest.raises(WebhookDestinationError):
        validate_webhook_destination("http://127.0.0.1:8080/hook", allow_test_local=False)
    with pytest.raises(WebhookDestinationError):
        validate_webhook_destination("https://localhost/hook", allow_test_local=False)
    with pytest.raises(WebhookDestinationError):
        validate_webhook_destination(
            "https://169.254.169.254/latest/meta-data/",
            allow_test_local=True,
        )
    with pytest.raises(WebhookDestinationError):
        validate_webhook_destination(
            "https://rebind.example.org/hook",
            allow_test_local=False,
            dns_resolver=lambda _host, _port: ("10.0.0.8",),
        )
    assert (
        validate_webhook_destination(
            "http://127.0.0.1:9123/hook",
            allow_test_local=True,
        )
        == "http://127.0.0.1:9123/hook"
    )
    assert (
        validate_webhook_destination(
            "https://dept.example.org/hook",
            allow_test_local=False,
            dns_resolver=lambda _host, _port: ("93.184.216.34",),
        )
        == "https://dept.example.org/hook"
    )


def test_production_forbids_test_local_webhooks() -> None:
    with pytest.raises(ValueError, match="DEPARTMENT_WEBHOOK_ALLOW_TEST_LOCAL"):
        Settings(
            environment=Environment.PRODUCTION,
            persistence_backend="postgres",
            database_url=SecretStr("postgresql+asyncpg://u:p@db.example.org:5432/app"),
            database_ssl_mode="require",
            auth_jwt_secret=SecretStr("prod-secret-key-at-least-32-chars-long!"),
            department_webhook_allow_test_local=True,
        )


@pytest.mark.asyncio
async def test_webhook_dispatcher_delivery_retry_and_idempotency() -> None:
    clock = _AdvancingClock(datetime(2026, 6, 1, 10, 0, tzinfo=UTC))
    settings = _test_settings()
    master_repo = InMemoryMasterDataRepository()
    now = clock.now_utc()
    await master_repo.apply_import_batch(
        departments=[
            DepartmentRecord(
                id=uuid4(),
                department_code="synth_facilities_maint",
                department_name="Synthetic Facilities",
                jurisdiction="Synthetic Campus",
                mock_webhook_endpoint="http://127.0.0.1:9999/dept-hook",
                is_active=True,
                source_version="synthetic-test",
                created_at=now,
                updated_at=now,
            )
        ],
        categories=[],
        mappings=[],
        update_strategy="overwrite",
        now=now,
    )
    delivery_repo = InMemoryDepartmentWebhookDeliveryRepository()
    calls: list[dict[str, Any]] = []
    statuses = [503, 200]

    async def fake_transport(
        url: str,
        payload: dict[str, Any],
        headers: dict[str, str],
        timeout: float,
    ) -> int:
        del url, headers, timeout
        calls.append(payload)
        return statuses.pop(0)

    dispatcher = DepartmentWebhookDispatcher(
        delivery_repo=delivery_repo,
        master_repo=master_repo,
        clock=clock,
        settings=settings,
        transport=fake_transport,
    )

    first = await dispatcher.dispatch_complaint_event(
        complaint_id="CMP-2026-00001",
        department_code="SYNTH_FACILITIES_MAINT",
        event_type="complaint.routed",
        complaint_status="under_review",
        idempotency_key="deptwh:CMP-2026-00001:routed",
        metadata={"category_code": "facilities_maintenance", "description": "SECRET_PII"},
    )
    assert first is not None
    assert first.delivery_status == WebhookDispatchStatus.RETRY_SCHEDULED
    assert first.attempt_count == 1
    assert "description" not in first.payload["metadata"]

    dup = await dispatcher.dispatch_complaint_event(
        complaint_id="CMP-2026-00001",
        department_code="SYNTH_FACILITIES_MAINT",
        event_type="complaint.routed",
        complaint_status="under_review",
        idempotency_key="deptwh:CMP-2026-00001:routed",
    )
    assert dup is not None
    assert dup.delivery_id == first.delivery_id
    assert len(calls) == 1

    clock.advance(10)
    retried = await dispatcher.retry_due_deliveries(limit=10)
    assert retried == 1
    stored = await delivery_repo.list_for_complaint("CMP-2026-00001")
    assert stored[0].delivery_status == WebhookDispatchStatus.DELIVERED
    assert stored[0].attempt_count == 2


@pytest.mark.asyncio
async def test_synthetic_master_data_csvs_import_and_route() -> None:
    settings = _test_settings()
    container = build_default_container(settings)
    depts_csv = (REPO_ROOT / "datasets" / "department_directory.csv").read_text(encoding="utf-8")
    cats_csv = (REPO_ROOT / "datasets" / "grievance_category_master.csv").read_text(
        encoding="utf-8"
    )
    maps_csv = (REPO_ROOT / "datasets" / "category_department_mappings.csv").read_text(
        encoding="utf-8"
    )
    summary = await container.master_data_service.validate_or_import(
        MasterDataImportRequest(
            departments_csv=depts_csv,
            categories_csv=cats_csv,
            mappings_csv=maps_csv,
            source_version="synthetic-demo-v1",
            dry_run=False,
        ),
        actor_id="admin_test",
    )
    assert summary.departments_created == 5
    assert summary.categories_created == 8
    assert summary.mappings_created == 8
    assert summary.errors == []

    cat_list = await container.master_data_service.list_categories(limit=50)
    codes = {item.category_code for item in cat_list.items}
    assert {
        "academic_support",
        "facilities_maintenance",
        "hostel_dining",
        "administration_records",
        "other_general",
    }.issubset(codes)


@pytest.mark.asyncio
async def test_voice_stt_validation_mock_and_telegram_confirmation() -> None:
    with pytest.raises(ValidationAppError):
        validate_audio_upload(
            filename="bad.exe",
            content_type="application/octet-stream",
            payload=b"123",
            duration_seconds=5,
            max_bytes=1024,
            max_duration_seconds=60,
        )
    with pytest.raises(ValidationAppError):
        validate_audio_upload(
            filename="long.ogg",
            content_type="audio/ogg",
            payload=b"123",
            duration_seconds=999,
            max_bytes=1024,
            max_duration_seconds=60,
        )

    stt = MockSpeechToTextProvider()
    res = await stt.transcribe(
        audio_bytes=b"MOCK_TRANSCRIPT: Water is leaking in Hostel Block B room 102.",
        filename="voice.ogg",
        content_type="audio/ogg",
        language_hint=Language.EN,
    )
    assert res.is_mock is True
    assert "Hostel Block B" in res.transcript

    settings = _test_settings()
    container = build_default_container(settings)
    adapter = TelegramBotAdapter(
        handler=container.telegram_handler,
        stt_provider=stt,
        settings=settings,
        audio_downloader=lambda _fid: _async_bytes(
            b"MOCK_TRANSCRIPT: Classroom lights not working in Academic Block Room 204."
        ),
    )

    fake_update = SimpleNamespace(
        effective_user=SimpleNamespace(id=777001),
        effective_chat=SimpleNamespace(id=777001),
        callback_query=None,
        effective_message=SimpleNamespace(
            text=None,
            voice=SimpleNamespace(
                file_id="voice_file_1",
                mime_type="audio/ogg",
                file_size=512,
                duration=8,
            ),
            audio=None,
        ),
    )
    norm = normalize_ptb_update(fake_update)  # type: ignore[arg-type]
    assert norm is not None
    assert norm.event_type == IncomingTelegramEventType.VOICE

    actions = await adapter.process_update(fake_update, deliver_replies=False)  # type: ignore[arg-type]
    assert len(actions) >= 1
    assert "Voice Transcript (mock):" in actions[0].text
    # Mandatory citizen confirmation: zero complaints persisted until citizen confirms
    existing = await container.complaint_repository.list_by_channel_user(
        originating_channel=Channel.TELEGRAM,
        channel_user_ref="777001",
    )
    assert len(existing) == 0


async def _async_bytes(data: bytes) -> bytes:
    return data


def test_web_ai_transcribe_endpoint() -> None:
    settings = _test_settings()
    app = create_app(settings=settings)
    assert settings.auth_signing_secret is not None
    token = create_signed_token(
        actor_id="student_voice_1",
        role=Role.STUDENT,
        signing_secret=settings.auth_signing_secret.get_secret_value(),
        channel="web",
        channel_user_ref="student_voice_1",
    )
    with TestClient(app) as client:
        resp = client.post(
            "/api/v1/ai/transcribe",
            headers={"Authorization": f"Bearer {token}"},
            files={
                "audio_file": (
                    "complaint.ogg",
                    b"MOCK_TRANSCRIPT: The classroom fan is broken in Room 101.",
                    "audio/ogg",
                )
            },
            data={"language_hint": "en", "duration_seconds": "6"},
        )
        assert resp.status_code == 200, resp.text
        data = resp.json()
        assert data["is_mock"] is True
        assert "Room 101" in data["transcript"]
        assert data["triage_draft"] is not None


@pytest.mark.asyncio
async def test_sentiment_staff_only_and_policy_gated_auto_resolution() -> None:
    settings = _test_settings()
    container = build_default_container(settings)
    depts_csv = (REPO_ROOT / "datasets" / "department_directory.csv").read_text(encoding="utf-8")
    cats_csv = (REPO_ROOT / "datasets" / "grievance_category_master.csv").read_text(
        encoding="utf-8"
    )
    maps_csv = (REPO_ROOT / "datasets" / "category_department_mappings.csv").read_text(
        encoding="utf-8"
    )
    await container.master_data_service.validate_or_import(
        MasterDataImportRequest(
            departments_csv=depts_csv,
            categories_csv=cats_csv,
            mappings_csv=maps_csv,
            source_version="synthetic-demo-v1",
            dry_run=False,
        ),
        actor_id="admin_test",
    )

    # 1. Routine auto-resolution-eligible subcategory -> transitions to RESOLUTION_PROPOSED
    routine = await container.complaint_service.create_complaint(
        ComplaintCreateRequest(
            originating_channel=Channel.WEB,
            channel_user_ref="stu_routine_1",
            language=Language.EN,
            category_code="routine_lighting",
            description="Tube light in classroom 204 is broken and not working.",
            location="Academic Block Room 204",
            urgency=UrgencyLevel.NORMAL,
            confirmed_by_submitter=True,
            classification_confidence=0.95,
        )
    )
    assert routine.status == ComplaintStatus.RESOLUTION_PROPOSED
    assert routine.resolution_proposed_by == "ai_system"
    assert routine.assigned_department_code == "synth_facilities_maint"
    assert routine.sentiment_label == SentimentLabel.NEGATIVE

    # Citizen schema does NOT expose internal sentiment metadata
    assert "sentiment_label" not in ComplaintResponse.model_fields
    assert "sentiment_label" in StaffComplaintListItemResponse.model_fields
    assert "sentiment_label" in StaffComplaintDetailResponse.model_fields

    # 2. Sensitive subcategory -> NEVER auto-resolved; stays AWAITING_REVIEW
    sensitive = await container.complaint_service.create_complaint(
        ComplaintCreateRequest(
            originating_channel=Channel.WEB,
            channel_user_ref="stu_sensitive_1",
            language=Language.EN,
            category_code="sensitive_safety",
            description="Urgent safety harassment threat near hostel corridor.",
            location="Hostel Corridor",
            urgency=UrgencyLevel.HIGH,
            confirmed_by_submitter=True,
            classification_confidence=0.95,
        )
    )
    assert sensitive.status == ComplaintStatus.AWAITING_REVIEW
    assert sensitive.sentiment_label == SentimentLabel.URGENT_DISTRESSED

    # 3. Sentiment analyzer direct multilingual check
    analyzer = SentimentAnalyzer(settings=settings, clock=container.clock)
    pos = analyzer.analyze("Thank you, the issue was helpful and resolved.")
    assert pos is not None and pos.label == SentimentLabel.POSITIVE

    # 4. Worker iteration sweeps department webhooks cleanly
    worker_summary = await run_worker_iteration(container)
    assert "department_webhooks_retried" in worker_summary

    # 5. SLA batch prediction parity with single prediction (dashboard optimization)
    from app.core.security import ActorContext

    actor = ActorContext(actor_id="OFF-PARITY-01", role=Role.OFFICER)
    single_pred = await container.sla_prediction_service.predict_for_complaint(
        routine.complaint_id,
        actor_id=actor.actor_id,
        persist=False,
    )
    batch_preds = await container.sla_prediction_service.predict_for_complaints_batch(
        [routine, sensitive],
        actor_id=actor.actor_id,
    )
    assert routine.complaint_id in batch_preds
    assert sensitive.complaint_id in batch_preds
    assert batch_preds[routine.complaint_id].risk_level == single_pred.risk_level
    assert (
        batch_preds[routine.complaint_id].prediction_status
        == single_pred.prediction_status
    )

    dash_summary = await container.complaint_workflow_service.get_dashboard_summary(actor)
    assert dash_summary.total_complaints == 2
    staff_rows = await container.complaint_workflow_service.list_staff_complaints(actor, limit=10)
    assert len(staff_rows) == 2
