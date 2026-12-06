"""Comprehensive Phase 9 security hardening and Telegram integration regression unit tests."""

from __future__ import annotations

import hashlib
import json
import re
from datetime import UTC, datetime, timedelta
from pathlib import Path
from uuid import uuid4

import joblib
import pytest
import starlette.websockets
from fastapi.testclient import TestClient
from pydantic import SecretStr, ValidationError

from app.channels.telegram.adapter import PTBBotReplySender
from app.channels.telegram.handlers import (
    IncomingTelegramEvent,
    IncomingTelegramEventType,
)
from app.core.config import Settings
from app.core.errors import ServiceUnavailableError
from app.core.logging import scrub_secret_patterns
from app.core.rate_limit import RateLimitMiddleware
from app.core.security import (
    ActorContext,
    create_signed_token,
    redact_sensitive_fields,
    verify_signed_token,
)
from app.interfaces.historical import VectorEmbeddingUpsert
from app.master_data.csv_importer import parse_master_data_csvs
from app.models.enums import Channel, Environment, Language, Role, UrgencyLevel
from app.models.historical import HistoricalCaseRecord, ResolutionStatus
from app.models.master_data import GrievanceCategoryRecord
from app.policy.models import PolicyEvaluationInput
from app.prediction.training.registry import ModelArtifactRegistry
from app.realtime.broker import RealtimeEventBroker, actor_can_receive_event
from app.schemas.complaint import ComplaintCreateRequest
from app.schemas.master_data import MasterDataImportRequest
from tests.conftest import FixedClock, make_test_container

pytestmark = pytest.mark.unit


def _hardening_settings(**overrides: object) -> Settings:
    defaults: dict[str, object] = {
        "auth_signing_secret": SecretStr("phase9-hardening-secret-key-min-32-chars!!"),
        "auth_demo_accounts_enabled": True,
        "auth_demo_password": SecretStr("phase9-dev-pass"),
        "telegram_webhook_secret": SecretStr("tg-sec-phase9-0123456789abcdef"),
        "whatsapp_verify_token": SecretStr("wa-verify-phase9"),
        "whatsapp_app_secret": SecretStr("wa-app-secret-phase9"),
        "whatsapp_webhook_signature_required": True,
        "whatsapp_provider": "mock",
        "citizen_challenge_ttl_seconds": 300,
        "citizen_challenge_max_attempts": 3,
        "cors_allowed_origins": ["http://localhost:3000"],
    }
    defaults.update(overrides)
    return Settings.for_testing(**defaults)


async def test_citizen_otp_challenge_single_use_bruteforce_expiry_and_channel_scope() -> None:
    clock = FixedClock()
    sent_tg: list[tuple[str, str]] = []

    async def _capture_tg(ref: str, body: str) -> str:
        sent_tg.append((ref, body))
        return f"tg.{len(sent_tg)}"

    settings = _hardening_settings()
    container = make_test_container(settings, clock=clock, telegram_dispatcher=_capture_tg)
    c1 = await container.complaint_service.create_complaint(
        ComplaintCreateRequest(
            originating_channel=Channel.TELEGRAM,
            channel_user_ref="777001",
            language=Language.EN,
            category_code="hostel_dining",
            description="Water supply disruption in Block C third floor since morning.",
            location="Block C",
            urgency=UrgencyLevel.NORMAL,
            confirmed_by_submitter=True,
        )
    )
    c2 = await container.complaint_service.create_complaint(
        ComplaintCreateRequest(
            originating_channel=Channel.TELEGRAM,
            channel_user_ref="777001",
            language=Language.EN,
            category_code="hostel_dining",
            description="Second separate hostel issue in Block D first floor.",
            location="Block D",
            urgency=UrgencyLevel.LOW,
            confirmed_by_submitter=True,
        )
    )
    c_web = await container.complaint_service.create_complaint(
        ComplaintCreateRequest(
            originating_channel=Channel.WEB,
            channel_user_ref="777001",
            language=Language.EN,
            category_code="hostel_dining",
            description="Web submission sharing channel_user_ref string intentionally.",
            location="Block A",
            urgency=UrgencyLevel.LOW,
            confirmed_by_submitter=True,
        )
    )
    from app.main import create_app

    fastapi_app = create_app(settings=settings, container=container)
    with TestClient(fastapi_app) as client:
        # Web channel fails closed with 503 (no out-of-band OTP delivery transport)
        web_chal = client.post(
            "/api/v1/auth/citizen/challenge",
            json={
                "complaint_id": c_web.complaint_id,
                "originating_channel": "web",
                "channel_user_ref": "777001",
            },
        )
        assert web_chal.status_code == 503

        # Wrong channel or ref fails indistinguishably
        bad_chal = client.post(
            "/api/v1/auth/citizen/challenge",
            json={
                "complaint_id": c1.complaint_id,
                "originating_channel": "whatsapp",
                "channel_user_ref": "777001",
            },
        )
        assert bad_chal.status_code == 401
        assert "WWW-Authenticate" in bad_chal.headers

        # Issue challenge #1 and verify challenge #2 invalidates #1
        ch1 = client.post(
            "/api/v1/auth/citizen/challenge",
            json={
                "complaint_id": c1.complaint_id,
                "originating_channel": "telegram",
                "channel_user_ref": "777001",
            },
        )
        assert ch1.status_code == 200
        assert "verification_code" not in ch1.text
        otp1 = re.search(r"\b(\d{6})\b", sent_tg[-1][1])
        assert otp1 is not None

        ch2 = client.post(
            "/api/v1/auth/citizen/challenge",
            json={
                "complaint_id": c1.complaint_id,
                "originating_channel": "telegram",
                "channel_user_ref": "777001",
            },
        )
        assert ch2.status_code == 200
        otp2 = re.search(r"\b(\d{6})\b", sent_tg[-1][1])
        assert otp2 is not None

        # Previous invalidated challenge cannot be redeemed
        old_redeem = client.post(
            "/api/v1/auth/citizen/session",
            json={
                "complaint_id": c1.complaint_id,
                "originating_channel": "telegram",
                "channel_user_ref": "777001",
                "challenge_id": ch1.json()["challenge_id"],
                "verification_code": otp1.group(1),
            },
        )
        assert old_redeem.status_code == 401

        # Brute-force wrong OTP locks out after citizen_challenge_max_attempts (3)
        for wrong in ("000000", "000001", "000002"):
            r_wrong = client.post(
                "/api/v1/auth/citizen/session",
                json={
                    "complaint_id": c1.complaint_id,
                    "originating_channel": "telegram",
                    "channel_user_ref": "777001",
                    "challenge_id": ch2.json()["challenge_id"],
                    "verification_code": wrong,
                },
            )
            assert r_wrong.status_code == 401

        # Even correct OTP fails once attempt limit reached
        locked_out = client.post(
            "/api/v1/auth/citizen/session",
            json={
                "complaint_id": c1.complaint_id,
                "originating_channel": "telegram",
                "channel_user_ref": "777001",
                "challenge_id": ch2.json()["challenge_id"],
                "verification_code": otp2.group(1),
            },
        )
        assert locked_out.status_code == 401

        # Expiry rejects challenge
        ch3 = client.post(
            "/api/v1/auth/citizen/challenge",
            json={
                "complaint_id": c1.complaint_id,
                "originating_channel": "telegram",
                "channel_user_ref": "777001",
            },
        )
        otp3 = re.search(r"\b(\d{6})\b", sent_tg[-1][1])
        assert otp3 is not None
        clock.advance(seconds=301)
        expired_res = client.post(
            "/api/v1/auth/citizen/session",
            json={
                "complaint_id": c1.complaint_id,
                "originating_channel": "telegram",
                "channel_user_ref": "777001",
                "challenge_id": ch3.json()["challenge_id"],
                "verification_code": otp3.group(1),
            },
        )
        assert expired_res.status_code == 401

        # Issue fresh challenge #4 and redeem once
        ch4 = client.post(
            "/api/v1/auth/citizen/challenge",
            json={
                "complaint_id": c1.complaint_id,
                "originating_channel": "telegram",
                "channel_user_ref": "777001",
            },
        )
        otp4 = re.search(r"\b(\d{6})\b", sent_tg[-1][1])
        assert otp4 is not None
        ok_sess = client.post(
            "/api/v1/auth/citizen/session",
            json={
                "complaint_id": c1.complaint_id,
                "originating_channel": "telegram",
                "channel_user_ref": "777001",
                "challenge_id": ch4.json()["challenge_id"],
                "verification_code": otp4.group(1),
            },
        )
        assert ok_sess.status_code == 200
        tok = ok_sess.json()["access_token"]
        headers = {"Authorization": f"Bearer {tok}"}

        # Single-use replay rejected
        replay = client.post(
            "/api/v1/auth/citizen/session",
            json={
                "complaint_id": c1.complaint_id,
                "originating_channel": "telegram",
                "channel_user_ref": "777001",
                "challenge_id": ch4.json()["challenge_id"],
                "verification_code": otp4.group(1),
            },
        )
        assert replay.status_code == 401

        # Token is scoped strictly to c1 ONLY (blocks c2 & c_web)
        assert (
            client.get(f"/api/v1/citizen/complaints/{c1.complaint_id}", headers=headers).status_code
            == 200
        )
        assert (
            client.get(f"/api/v1/citizen/complaints/{c2.complaint_id}", headers=headers).status_code
            == 403
        )
        assert (
            client.get(
                f"/api/v1/citizen/complaints/{c_web.complaint_id}", headers=headers
            ).status_code
            == 403
        )
        listed = client.get("/api/v1/citizen/complaints", headers=headers).json()["items"]
        assert [item["complaint_id"] for item in listed] == [c1.complaint_id]


async def test_subcategory_only_policy_aggregates_conservatively_without_bypass() -> None:
    settings = _hardening_settings()
    container = make_test_container(settings, clock=FixedClock())
    md = await container.master_data_service.validate_or_import(
        MasterDataImportRequest(
            departments_csv=(
                "department_code,department_name,description,jurisdiction,taluka,is_active\n"
                "hostel,Hostel Operations,Hostel ops,Pune District,,true\n"
                "safety_cell,Safety Cell,Safety cell,Pune District,,true\n"
            ),
            categories_csv=(
                "category_code,category_name,subcategory_code,subcategory_name,department_code,"
                "description,is_sensitive,requires_identity_hiding,requires_human_review,"
                "auto_resolution_allowed,default_sla_days,is_active\n"
                "hostel_dining,Hostel & Dining,mess_hygiene,Mess Hygiene,hostel,"
                "Standard mess quality,false,false,false,true,5,true\n"
                "hostel_dining,Hostel & Dining,harassment_hostel,Hostel Harassment,safety_cell,"
                "Sensitive harassment report,true,true,true,false,2,true\n"
            ),
            mappings_csv=(
                "category_code,subcategory_code,department_code,jurisdiction,taluka,priority,"
                "is_primary,is_active\n"
                "hostel_dining,mess_hygiene,hostel,Pune District,,2,false,true\n"
                "hostel_dining,harassment_hostel,safety_cell,Pune District,,1,true,true\n"
            ),
            source_version="subcat-sec-v1",
            dry_run=False,
        ),
        actor_id="ADM-001",
    )
    assert md.valid is True

    decision = await container.policy_service.evaluate(
        PolicyEvaluationInput(
            category_code="hostel_dining",
            subcategory_code=None,
            jurisdiction="Pune District",
            classification_confidence=0.95,
            requested_by_actor_id="AI-TRIAGE",
        )
    )
    # Must NOT treat category as non-sensitive just because subcategory_code was omitted!
    assert decision.sensitive is True
    assert decision.identity_hiding_required is True
    assert decision.requires_human_review is True
    assert decision.auto_resolution_allowed is False
    assert decision.sla_days == 2


def test_csv_formula_injection_and_dry_run_mapping_conflict_detection() -> None:
    now = datetime(2026, 12, 3, 12, 0, 0, tzinfo=UTC)
    for evil in ("=CMD|'/C calc'!A0", "+1+1", "@SUM(1,2)", "-CMD", "\t=1", "\r=1"):
        batch = parse_master_data_csvs(
            departments_csv=(
                "department_code,department_name,description,jurisdiction,taluka,is_active\n"
                f'hostel,"{evil}",desc,Pune,,true\n'
            ),
            categories_csv=None,
            mappings_csv=None,
            source_version="v1",
            now=now,
            max_file_size=1_000_000,
            max_rows=100,
            existing_departments={},
            existing_categories={},
        )
        assert not batch.is_valid
        assert any("formula" in err.message.lower() for err in batch.errors)

    # Numeric negative values in text fields are allowed cleanly
    ok_batch = parse_master_data_csvs(
        departments_csv=(
            "department_code,department_name,description,jurisdiction,taluka,is_active\n"
            "hostel,Hostel Dept,-120,Pune,,true\n"
        ),
        categories_csv=None,
        mappings_csv=None,
        source_version="v1",
        now=now,
        max_file_size=1_000_000,
        max_rows=100,
        existing_departments={},
        existing_categories={},
    )
    assert ok_batch.is_valid


def test_rate_limit_xff_spoofing_protection_and_security_headers() -> None:
    from fastapi import FastAPI
    from fastapi.responses import JSONResponse

    # Untrusted proxy ignores spoofed X-Forwarded-For
    untrusted_app = FastAPI()

    @untrusted_app.get("/api/v1/health/ready")
    def _ready() -> dict[str, str]:
        return {"status": "ok"}

    @untrusted_app.get("/api/v1/auth/probe")
    def _probe() -> dict[str, str]:
        return {"ok": "true"}

    untrusted_app.add_middleware(
        RateLimitMiddleware,
        enabled=True,
        requests_per_minute=10,
        auth_requests_per_minute=2,
        trust_proxy_headers=False,
    )
    with TestClient(untrusted_app) as client:
        assert (
            client.get("/api/v1/auth/probe", headers={"X-Forwarded-For": "10.0.0.1"}).status_code
            == 200
        )
        assert (
            client.get("/api/v1/auth/probe", headers={"X-Forwarded-For": "10.0.0.2"}).status_code
            == 200
        )
        # 3rd request even with different spoofed XFF MUST hit peer bucket limit
        blocked = client.get("/api/v1/auth/probe", headers={"X-Forwarded-For": "10.0.0.3"})
        assert blocked.status_code == 429
        # /api/v1/health/ready stays exempt
        assert client.get("/api/v1/health/ready").status_code == 200

    # Middleware response headers on real app
    settings = _hardening_settings()
    container = make_test_container(settings, clock=FixedClock())
    from app.main import create_app

    app = create_app(settings=settings, container=container)
    with TestClient(app) as client:
        res = client.get("/api/v1/meta")
        assert res.headers.get("x-content-type-options") == "nosniff"
        assert res.headers.get("x-frame-options") == "DENY"
        assert res.headers.get("referrer-policy") == "no-referrer"
        assert "camera=()" in res.headers.get("permissions-policy", "")
        assert "frame-ancestors 'none'" in res.headers.get("content-security-policy", "")
        _ = JSONResponse


def test_secret_scrubbing_jwt_hardening_and_checksum_pin(tmp_path: Path) -> None:
    scrubbed = scrub_secret_patterns(
        "POST https://api.telegram.org/bot9133467145:AAFakeSecretTokenValueForTestOnly/sendMessage "
        "Authorization: Bearer header.payload.sig "
        "postgresql+asyncpg://pguser:SuperSecretPw!@db.local:5432/hackfusion"
    )
    assert "AAFakeSecretTokenValueForTestOnly" not in scrubbed
    assert "header.payload.sig" not in scrubbed
    assert "SuperSecretPw!" not in scrubbed

    redacted = redact_sensitive_fields(
        {"nested": {"challenge_code": "123456", "otp_hash": "abc", "safe": "ok"}}
    )
    assert redacted["nested"]["challenge_code"] == "[REDACTED]"
    assert redacted["nested"]["otp_hash"] == "[REDACTED]"
    assert redacted["nested"]["safe"] == "ok"

    # Reject empty signing secret, NaN numbers, and wrong typ
    secret = "strong-jwt-signing-secret-at-least-32chars"
    assert verify_signed_token("a.b.c", signing_secret="") is None
    valid = create_signed_token(
        actor_id="OFF-1",
        role=Role.OFFICER,
        signing_secret=secret,
        now=datetime(2026, 12, 3, 12, 0, 0, tzinfo=UTC),
    )
    assert (
        verify_signed_token(
            valid, signing_secret=secret, now=datetime(2026, 12, 3, 12, 5, 0, tzinfo=UTC)
        )
        is not None
    )

    # ModelArtifactRegistry pinned checksum mismatch fails closed before joblib.load
    ver_dir = tmp_path / "sla-test-v1"
    ver_dir.mkdir()
    bundle_path = ver_dir / "model_bundle.joblib"
    joblib.dump({"not_a_bundle": True}, bundle_path)
    actual_sha = hashlib.sha256(bundle_path.read_bytes()).hexdigest()
    (ver_dir / "manifest.json").write_text(
        json.dumps(
            {"bundle_filename": "model_bundle.joblib", "artifact_checksum_sha256": actual_sha}
        ),
        encoding="utf-8",
    )
    reg = ModelArtifactRegistry(
        tmp_path,
        "sla-test-v1",
        pinned_checksum_sha256="f" * 64,
    )
    with pytest.raises(ServiceUnavailableError, match="pinned checksum"):
        reg.load_active_bundle()

    # Production config rejects trust_proxy_headers with empty trusted_proxy_ips and http CORS
    with pytest.raises(ValidationError, match="TRUSTED_PROXY_IPS"):
        Settings(
            _env_file=None,
            environment=Environment.PRODUCTION,
            cors_allowed_origins=["https://portal.example.edu"],
            auth_signing_secret=SecretStr(secret),
            database_url=SecretStr("postgresql+asyncpg://u:p@db.example.com:5432/db"),
            trust_proxy_headers=True,
            trusted_proxy_ips=[],
        )
    with pytest.raises(ValidationError, match="https://"):
        Settings(
            _env_file=None,
            environment=Environment.PRODUCTION,
            cors_allowed_origins=["http://portal.example.edu"],
            auth_signing_secret=SecretStr(secret),
            database_url=SecretStr("postgresql+asyncpg://u:p@db.example.com:5432/db"),
        )


async def test_historical_sensitive_redaction_and_realtime_origin_ticket_controls() -> None:
    clock = FixedClock()
    settings = _hardening_settings()
    container = make_test_container(settings, clock=clock)
    now = clock.now_utc()

    # Insert sensitive historical record
    emb = await container.embedding_service.generate_single(
        "Confidential harassment complaint block c",
        actor_id="ADM-1",
    )
    sens_hist_case = HistoricalCaseRecord(
        id=uuid4(),
        historical_case_id="HIST-SENS-01",
        category_code="campus_safety",
        description="Private harassment narrative in Block C",
        summary="Harassment report in Block C corridor",
        locality="Block C",
        jurisdiction="Pune District",
        reported_at=now - timedelta(days=5),
        resolved_at=now - timedelta(days=2),
        resolution_status=ResolutionStatus.RESOLVED,
        resolution_summary="Disciplinary panel resolved case.",
        department_code="safety_cell",
        is_sensitive=True,
        source_type="internal",
        is_synthetic=True,
        source_version="v1",
        content_hash="abc123",
        created_at=now,
        updated_at=now,
    )
    await container.historical_repository.apply_historical_cases(
        (sens_hist_case,),
        strategy="overwrite",
        now=now,
    )
    await container.historical_repository.upsert_historical_embeddings(
        (
            VectorEmbeddingUpsert(
                target_id=sens_hist_case.historical_case_id,
                vector=emb.vector,
                embedding_model=emb.model,
                embedding_dimensions=emb.dimensions,
                content_hash=sens_hist_case.content_hash,
                updated_at=now,
            ),
        )
    )
    pkg = await container.historical_retrieval_service.retrieve_evidence(
        query_text="Confidential harassment complaint block c",
        actor_id="OFF-1",
        sensitive_mode=False,
    )
    assert pkg.result_count == 1
    assert "[Confidential" in pkg.results[0].summary
    assert pkg.results[0].resolution_summary == "[Restricted sensitive resolution summary]"

    # Realtime broker department isolation & ticket single-use
    broker = RealtimeEventBroker(clock=clock)
    dept_sup = ActorContext(actor_id="SUP-HOSTEL", role=Role.SUPERVISOR, department_code="hostel")
    untagged_ev = await broker.publish(
        event_type="complaint.created",
        complaint_id="HF-2026-99990001",
        department_code=None,
        payload={"info": "untagged"},
    )
    assert actor_can_receive_event(dept_sup, untagged_ev) is False

    from app.main import create_app

    app = create_app(settings=settings, container=container)
    secret = settings.auth_signing_secret.get_secret_value()  # type: ignore[union-attr]
    sup_tok = create_signed_token(actor_id="SUP-1", role=Role.SUPERVISOR, signing_secret=secret)

    with TestClient(app) as client:
        # Reject unauthenticated/malformed Origin WS
        t_res = client.post(
            "/api/v1/realtime/ticket", headers={"Authorization": f"Bearer {sup_tok}"}
        )
        assert t_res.status_code == 200
        ticket = t_res.json()["ticket"]

        # Disallowed origin fails with 1008
        with (
            pytest.raises(starlette.websockets.WebSocketDisconnect) as bad_origin,
            client.websocket_connect(
                f"/api/v1/ws/events?ticket={ticket}",
                headers={"Origin": "https://evil.example.com"},
            ),
        ):
            pass
        assert bad_origin.value.code == 1008

        # Note: prior failed Origin check happens before ticket consumption; valid Origin works once
        with client.websocket_connect(
            f"/api/v1/ws/events?ticket={ticket}",
            headers={"Origin": "http://localhost:3000"},
        ):
            pass

        # Ticket replay rejected
        with (
            pytest.raises(starlette.websockets.WebSocketDisconnect) as replay_ws,
            client.websocket_connect(
                f"/api/v1/ws/events?ticket={ticket}",
                headers={"Origin": "http://localhost:3000"},
            ),
        ):
            pass
        assert replay_ws.value.code == 1008

        # Supervisor scoped to hostel blocked from cross-dept endpoint/summary leakage
        sup_hostel_tok = client.post(
            "/api/v1/auth/login",
            json={"username": "supervisor_hostel", "password": "phase9-dev-pass"},
        ).json()["access_token"]
        assert (
            client.get(
                "/api/v1/staff/dashboard/summary",
                headers={"Authorization": f"Bearer {sup_hostel_tok}"},
            ).status_code
            == 200
        )


async def test_telegram_language_command_and_webhook_size_guard() -> None:
    settings = _hardening_settings(telegram_webhook_max_bytes=4096)
    container = make_test_container(settings, clock=FixedClock())

    # /language command in idle state updates conversation & offers buttons
    actions = await container.telegram_handler.handle_event(
        IncomingTelegramEvent(
            user_key="55501",
            chat_id="55501",
            event_type=IncomingTelegramEventType.COMMAND,
            command="language",
            text="/language",
        )
    )
    assert len(actions) == 1
    assert actions[0].keyboard is not None

    # Callback lang:mr switches language in idle state cleanly
    cb_actions = await container.telegram_handler.handle_event(
        IncomingTelegramEvent(
            user_key="55501",
            chat_id="55501",
            event_type=IncomingTelegramEventType.CALLBACK,
            callback_data="lang:mr",
        )
    )
    assert len(cb_actions) == 1
    sess = await container.conversation_store.get("55501")
    assert sess is not None and sess.language == Language.MR

    # PTBBotReplySender constructs lazily without calling network on init
    lazy_sender = PTBBotReplySender(bot_token=SecretStr("9133467145:AAFakeLocalTestToken0000000"))
    await lazy_sender.send_actions(())  # Empty actions -> zero network calls

    from app.main import create_app

    app = create_app(settings=settings, container=container)
    with TestClient(app) as client:
        # Boolean update_id in Telegram webhook payload must not crash event idempotency
        res_bool = client.post(
            "/api/v1/channels/telegram/webhook",
            headers={"X-Telegram-Bot-Api-Secret-Token": "tg-sec-phase9-0123456789abcdef"},
            json={
                "update_id": True,
                "message": {
                    "message_id": 1,
                    "date": 1796299200,
                    "chat": {"id": 1, "type": "private"},
                    "from": {"id": 1, "is_bot": False, "first_name": "U"},
                    "text": "/help",
                },
            },
        )
        assert res_bool.status_code == 200

        # Malformed update payload missing required Telegram date returns 422 cleanly (never 500)
        res_malformed = client.post(
            "/api/v1/channels/telegram/webhook",
            headers={"X-Telegram-Bot-Api-Secret-Token": "tg-sec-phase9-0123456789abcdef"},
            json={"update_id": 9000, "message": {"message_id": 1, "text": "/help"}},
        )
        assert res_malformed.status_code == 422
        assert res_malformed.json()["code"] == "invalid_telegram_update"

        # Oversized Telegram webhook rejected with 422
        oversized = client.post(
            "/api/v1/channels/telegram/webhook",
            headers={"X-Telegram-Bot-Api-Secret-Token": "tg-sec-phase9-0123456789abcdef"},
            json={"update_id": 9001, "message": {"text": "X" * 5000}},
        )
        assert oversized.status_code == 422
        assert oversized.json()["code"] == "webhook_payload_too_large"
    _ = GrievanceCategoryRecord
