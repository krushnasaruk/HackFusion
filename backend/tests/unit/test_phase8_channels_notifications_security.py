"""Unit tests for Phase 8 JWT auth, WhatsApp transport, rate limit, notifications, and realtime."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import uuid4

import httpx
import pytest
from fastapi.testclient import TestClient
from pydantic import SecretStr, ValidationError

from app.channels.whatsapp.client import (
    HttpxWhatsAppTransport,
    MockWhatsAppTransport,
    WhatsAppRateLimitError,
)
from app.channels.whatsapp.handlers import parse_whatsapp_webhook_payload
from app.channels.whatsapp.templates import whatsapp_unsupported_media_message
from app.core.config import Settings
from app.core.security import (
    ActorContext,
    create_signed_token,
    verify_signed_token,
    verify_whatsapp_signature,
)
from app.infrastructure.observability import LangfuseCompatibleTracer, sanitize_trace_attributes
from app.main import create_app
from app.models.enums import (
    Channel,
    Environment,
    Language,
    NotificationChannel,
    NotificationDeliveryStatus,
    NotificationEventType,
    Role,
)
from app.models.ids import generate_complaint_id
from app.models.phase8 import RealtimeEvent
from app.notifications.channels import (
    EmailNotificationSender,
    SMSNotificationSender,
    TelegramNotificationSender,
    WhatsAppNotificationSender,
)
from app.realtime.broker import RealtimeEventBroker, actor_can_receive_event
from tests.conftest import FixedClock, make_test_container

pytestmark = pytest.mark.unit


def test_signed_jwt_token_roundtrip_and_failure_modes() -> None:
    secret = "test-signing-secret-with-plenty-of-entropy-123456"
    now = datetime(2026, 12, 3, 12, 0, 0, tzinfo=UTC)
    token = create_signed_token(
        actor_id="OFF-HOSTEL-1",
        role=Role.OFFICER,
        signing_secret=secret,
        issuer="hackfusion-api",
        ttl_seconds=600,
        now=now,
        department_code="hostel",
        scopes=("complaints:read",),
    )

    decoded = verify_signed_token(
        token,
        signing_secret=secret,
        expected_issuer="hackfusion-api",
        now=now + timedelta(seconds=60),
    )
    assert decoded is not None
    assert decoded.actor_id == "OFF-HOSTEL-1"
    assert decoded.role == Role.OFFICER
    assert decoded.department_code == "hostel"

    # Expired token fails closed
    assert (
        verify_signed_token(
            token,
            signing_secret=secret,
            expected_issuer="hackfusion-api",
            now=now + timedelta(seconds=601),
        )
        is None
    )
    # Wrong secret & issuer fail closed
    assert verify_signed_token(token, signing_secret="wrong-secret", now=now) is None
    assert (
        verify_signed_token(token, signing_secret=secret, expected_issuer="other", now=now) is None
    )


def test_production_config_validation_guards_phase8_settings() -> None:
    with pytest.raises(ValidationError, match="AUTH_DEMO_ACCOUNTS_ENABLED"):
        Settings(
            _env_file=None,
            environment=Environment.PRODUCTION,
            cors_allowed_origins=["https://portal.example.edu"],
            auth_demo_accounts_enabled=True,
        )

    with pytest.raises(ValidationError, match="WHATSAPP_WEBHOOK_SIGNATURE_REQUIRED"):
        Settings(
            _env_file=None,
            environment=Environment.PRODUCTION,
            cors_allowed_origins=["https://portal.example.edu"],
            whatsapp_webhook_signature_required=False,
        )

    with pytest.raises(ValidationError, match="RATE_LIMIT_ENABLED"):
        Settings(
            _env_file=None,
            environment=Environment.PRODUCTION,
            cors_allowed_origins=["https://portal.example.edu"],
            rate_limit_enabled=False,
        )

    with pytest.raises(ValidationError, match="at least 32 characters"):
        Settings(
            _env_file=None,
            environment=Environment.PRODUCTION,
            cors_allowed_origins=["https://portal.example.edu"],
            auth_signing_secret=SecretStr("short"),
        )

    prod_unpinned = Settings(
        _env_file=None,
        environment=Environment.PRODUCTION,
        cors_allowed_origins=["https://portal.example.edu"],
        auth_signing_secret=SecretStr("super-long-production-signing-secret-32chars"),
        database_url=SecretStr("postgresql+asyncpg://postgres:pw@db.example.com:5432/app"),
        database_ssl_mode="require",
    )
    assert any(
        "PREDICTION_PINNED_MODEL_CHECKSUM" in w
        for w in prod_unpinned.evaluate_production_readiness()
    )

    prod_ready = Settings(
        _env_file=None,
        environment=Environment.PRODUCTION,
        cors_allowed_origins=["https://portal.example.edu"],
        auth_signing_secret=SecretStr("super-long-production-signing-secret-32chars"),
        database_url=SecretStr("postgresql+asyncpg://postgres:pw@db.example.com:5432/app"),
        database_ssl_mode="require",
        prediction_pinned_model_checksum="a" * 64,
    )
    assert prod_ready.evaluate_production_readiness() == ()


def test_whatsapp_signature_and_payload_parsing() -> None:
    import hashlib
    import hmac

    raw_body = b'{"object":"whatsapp_business_account","entry":[]}'
    secret = "meta-app-secret-key"
    digest = hmac.new(secret.encode("utf-8"), raw_body, hashlib.sha256).hexdigest()

    assert verify_whatsapp_signature(
        raw_body=raw_body,
        signature_header=f"sha256={digest}",
        app_secret=secret,
    )
    assert not verify_whatsapp_signature(
        raw_body=raw_body,
        signature_header="sha256=" + ("0" * 64),
        app_secret=secret,
    )
    assert not verify_whatsapp_signature(
        raw_body=raw_body,
        signature_header="invalid",
        app_secret=secret,
    )

    now = datetime(2026, 12, 3, 12, 0, 0, tzinfo=UTC)
    sample_payload = {
        "object": "whatsapp_business_account",
        "entry": [
            {
                "id": "waba-1",
                "changes": [
                    {
                        "field": "messages",
                        "value": {
                            "metadata": {"phone_number_id": "123456"},
                            "messages": [
                                {
                                    "from": "919876543210",
                                    "id": "wamid.msg.1",
                                    "timestamp": "1796299200",
                                    "type": "text",
                                    "text": {"body": "Water leak in hostel bathroom"},
                                },
                                {
                                    "from": "919876543210",
                                    "id": "wamid.aud.2",
                                    "timestamp": "1796299205",
                                    "type": "audio",
                                },
                            ],
                            "statuses": [
                                {
                                    "id": "wamid.tmpl.99",
                                    "status": "delivered",
                                    "timestamp": "1796299210",
                                    "recipient_id": "919876543210",
                                }
                            ],
                        },
                    }
                ],
            }
        ],
    }
    msgs, statuses = parse_whatsapp_webhook_payload(sample_payload, now=now)
    assert len(msgs) == 2
    assert msgs[0].channel == Channel.WHATSAPP
    assert msgs[0].external_message_id == "wamid.msg.1"
    assert msgs[0].original_message == "Water leak in hostel bathroom"
    assert msgs[1].unsupported_media_type == "audio"
    assert "Audio, voice notes" in whatsapp_unsupported_media_message(Language.EN)
    assert len(statuses) == 1
    assert statuses[0].status == NotificationDeliveryStatus.DELIVERED


async def test_httpx_whatsapp_transport_retries_rate_limit_and_normalizes_errors(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls = 0

    async def fake_post(self: Any, url: str, **kwargs: Any) -> httpx.Response:
        nonlocal calls
        calls += 1
        req = httpx.Request("POST", url)
        if calls == 1:
            return httpx.Response(429, headers={"Retry-After": "0"}, request=req)
        return httpx.Response(200, json={"messages": [{"id": "wamid.live.ok"}]}, request=req)

    monkeypatch.setattr(httpx.AsyncClient, "post", fake_post)
    client = HttpxWhatsAppTransport(
        access_token=SecretStr("secret-wa-token"),
        phone_number_id="555001",
        max_retries=2,
    )
    res = await client.send_text(to_wa_id="919876543210", text="Hello")
    assert calls == 2
    assert res.provider_message_id == "wamid.live.ok"

    # Exhausted retries normalize to WhatsAppRateLimitError without token in string
    async def always_429(self: Any, url: str, **kwargs: Any) -> httpx.Response:
        return httpx.Response(429, headers={"Retry-After": "0"}, request=httpx.Request("POST", url))

    monkeypatch.setattr(httpx.AsyncClient, "post", always_429)
    with pytest.raises(WhatsAppRateLimitError) as exc_info:
        await client.send_text(to_wa_id="919876543210", text="Retry exhaust")
    assert "secret-wa-token" not in str(exc_info.value)


def test_rate_limit_middleware_blocks_burst_and_exempts_health() -> None:
    settings = Settings.for_testing(
        rate_limit_enabled=True,
        rate_limit_requests_per_minute=5,
        rate_limit_auth_requests_per_minute=3,
    )
    container = make_test_container(settings, clock=FixedClock())
    app = create_app(settings=settings, container=container)

    with TestClient(app) as client:
        for _ in range(5):
            assert client.get("/api/v1/meta").status_code == 200
        blocked = client.get("/api/v1/meta")
        assert blocked.status_code == 429
        assert blocked.json()["code"] == "rate_limit_exceeded"
        assert blocked.headers["retry-after"] == "60"
        # Health liveness remains accessible for probes
        assert client.get("/health").status_code == 200


async def test_notification_privacy_preferences_retries_and_stubs() -> None:
    settings = Settings.for_testing(notification_max_retries=1)
    container = make_test_container(settings, clock=FixedClock())

    # Disable WhatsApp preference so only in-app triggers
    await container.notification_service.update_preferences(
        channel=Channel.WHATSAPP,
        user_ref="919876540000",
        preferred_language=Language.HI,
        in_app_enabled=True,
        telegram_enabled=False,
        whatsapp_enabled=False,
        email_enabled=False,
        sms_enabled=False,
    )
    valid_cid = generate_complaint_id()
    sent = await container.notification_service.notify_event(
        event_type=NotificationEventType.STATUS_CHANGED,
        recipient_user_ref="919876540000",
        originating_channel=Channel.WHATSAPP,
        complaint_id=valid_cid,
        language=Language.EN,
        status_label="under_review",
        detail_summary="Sensitive harassment details that must be masked",
        idempotency_prefix="notif-test-1",
        force_sensitive_redaction=True,
    )
    assert len(sent) == 1
    assert sent[0].recipient_channel == NotificationChannel.IN_APP
    assert sent[0].is_sensitive_redacted is True
    assert "harassment" not in sent[0].body.lower()
    assert sent[0].language == Language.HI

    # Idempotent replay returns same record without extra delivery
    replay = await container.notification_service.notify_event(
        event_type=NotificationEventType.STATUS_CHANGED,
        recipient_user_ref="919876540000",
        originating_channel=Channel.WHATSAPP,
        complaint_id=valid_cid,
        language=Language.EN,
        status_label="under_review",
        idempotency_prefix="notif-test-1",
        force_sensitive_redaction=True,
    )
    assert replay[0].notification_id == sent[0].notification_id

    # Failing WhatsApp sender records telemetry failure cleanly
    failing_wa = WhatsAppNotificationSender(MockWhatsAppTransport(always_fail=True))
    res = await failing_wa.send(sent[0])
    assert res.accepted is False
    assert res.retryable is True

    # Future email/SMS adapters and unconfigured Telegram fail safely without real external sends
    assert (await EmailNotificationSender().send(sent[0])).skipped is True
    assert (await SMSNotificationSender().send(sent[0])).skipped is True
    assert (await TelegramNotificationSender().send(sent[0])).skipped is True
    assert isinstance(uuid4().hex, str)


def test_langfuse_tracer_and_realtime_role_scoping() -> None:
    sanitized = sanitize_trace_attributes(
        {
            "description": "Private medical grievance",
            "original_message": "Harassment text",
            "email": "student@example.edu",
            "phone": "9876543210",
            "complaint_id": "HF-2026-99887766",
            "category_code": "hostel_dining",
        }
    )
    assert "description" not in sanitized
    assert "original_message" not in sanitized
    assert sanitized["email"] == "[REDACTED]"
    assert sanitized["phone"] == "[REDACTED]"
    assert sanitized["complaint_id"] == "HF-2026-99887766"

    tracer = LangfuseCompatibleTracer(enabled=True, langfuse_enabled=False)
    tracer.trace_event("ai.triage", attributes={"description": "secret text", "stage": "done"})
    assert len(tracer.events) == 1
    assert "description" not in tracer.events[0].attributes

    # Real-time role & ownership isolation
    ev_citizen_a = RealtimeEvent(
        event_id="evt-1",
        sequence=1,
        event_type="complaint.status_changed",
        timestamp=datetime(2026, 12, 3, 12, 0, 0, tzinfo=UTC),
        complaint_id="HF-2026-11111111",
        department_code="hostel",
        target_roles=(Role.OFFICER, Role.SUPERVISOR, Role.STUDENT),
        target_actor_ids=("stu-a",),
        payload={"status": "under_review"},
    )
    stu_a = ActorContext(actor_id="stu-a", role=Role.STUDENT)
    stu_b = ActorContext(actor_id="stu-b", role=Role.STUDENT)
    off_hostel = ActorContext(actor_id="off-h", role=Role.OFFICER, department_code="hostel")
    off_fac = ActorContext(actor_id="off-f", role=Role.OFFICER, department_code="facilities")
    sup = ActorContext(actor_id="sup-1", role=Role.SUPERVISOR)

    assert actor_can_receive_event(stu_a, ev_citizen_a) is True
    assert actor_can_receive_event(stu_b, ev_citizen_a) is False
    assert actor_can_receive_event(off_hostel, ev_citizen_a) is True
    assert actor_can_receive_event(off_fac, ev_citizen_a) is False
    assert actor_can_receive_event(sup, ev_citizen_a) is True
    assert RealtimeEventBroker._parse_last_event_seq("evt-42") == 42
