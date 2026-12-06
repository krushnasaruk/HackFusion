"""Stage B security remediation tests for Task 1 (Citizen Auth) and Task 2 (Subcategory Policy)."""

from __future__ import annotations

import logging
import re
from typing import Any
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient
from pydantic import SecretStr

from app.channels.whatsapp.client import MockWhatsAppTransport
from app.core.config import Settings
from app.core.errors import ServiceUnavailableError, ValidationAppError
from app.core.logging import APP_LOGGER_NAME
from app.core.security import ActorContext
from app.infrastructure.phase8_repository import InMemoryCitizenChallengeRepository
from app.main import create_app
from app.models.enums import (
    Channel,
    ComplaintStatus,
    Language,
    NotificationChannel,
    Role,
    UrgencyLevel,
)
from app.models.master_data import (
    CategoryDepartmentMappingRecord,
    DepartmentRecord,
    GrievanceCategoryRecord,
)
from app.notifications.channels import TelegramNotificationSender, WhatsAppNotificationSender
from app.policy.models import PolicyAction, PolicyEvaluationInput
from app.schemas.complaint import ComplaintCreateRequest
from app.schemas.master_data import MasterDataImportRequest
from tests.conftest import FixedClock, make_test_container

pytestmark = pytest.mark.unit


def _stage_b_settings(**overrides: object) -> Settings:
    defaults: dict[str, object] = {
        "auth_signing_secret": SecretStr("stage-b-signing-secret-key-min-32-chars!!"),
        "telegram_webhook_secret": SecretStr("tg-sec-stage-b-0123456789abcdef"),
        "whatsapp_verify_token": SecretStr("wa-verify-stage-b"),
        "whatsapp_app_secret": SecretStr("wa-app-secret-stage-b"),
        "whatsapp_provider": "mock",
        "citizen_challenge_ttl_seconds": 300,
        "citizen_challenge_max_attempts": 3,
        "rate_limit_enabled": False,
        "cors_allowed_origins": ["http://localhost:3000"],
    }
    defaults.update(overrides)
    return Settings.for_testing(**defaults)


def _extract_otp(message: str) -> str:
    match = re.search(r"\b(\d{6})\b", message)
    assert match is not None, f"Expected 6-digit OTP in message: {message!r}"
    return match.group(1)


# ---------------------------------------------------------------------------
# TASK 1 — Citizen Verification Challenge Hardening
# ---------------------------------------------------------------------------


async def test_task1_valid_whatsapp_invalid_expired_replay_and_bruteforce() -> None:
    clock = FixedClock()
    wa_transport = MockWhatsAppTransport()
    settings = _stage_b_settings()
    container = make_test_container(settings, clock=clock)
    container.notification_service._senders[NotificationChannel.WHATSAPP] = (
        WhatsAppNotificationSender(wa_transport)
    )

    wa_complaint = await container.complaint_service.create_complaint(
        ComplaintCreateRequest(
            originating_channel=Channel.WHATSAPP,
            channel_user_ref="919876543210",
            language=Language.EN,
            category_code="hostel_dining",
            description="Hostel water purifier needs servicing urgently.",
            location="Hostel B",
            urgency=UrgencyLevel.NORMAL,
            confirmed_by_submitter=True,
        )
    )

    app = create_app(settings=settings, container=container)
    with TestClient(app) as client:
        # 1. Valid WhatsApp challenge issuance (OTP delivered out-of-band, never in response)
        before_wa_count = len(wa_transport.sent_messages)
        ch1 = client.post(
            "/api/v1/auth/citizen/challenge",
            json={
                "complaint_id": wa_complaint.complaint_id,
                "originating_channel": "whatsapp",
                "channel_user_ref": "919876543210",
            },
        )
        assert ch1.status_code == 200
        assert len(wa_transport.sent_messages) == before_wa_count + 1
        assert "verification_code" not in ch1.text
        otp1 = _extract_otp(str(wa_transport.sent_messages[-1].body_parameters))
        assert otp1 not in ch1.text

        # 2. Invalid OTP increments attempts and fails closed with 401
        bad_attempt = client.post(
            "/api/v1/auth/citizen/session",
            json={
                "complaint_id": wa_complaint.complaint_id,
                "originating_channel": "whatsapp",
                "channel_user_ref": "919876543210",
                "challenge_id": ch1.json()["challenge_id"],
                "verification_code": "000000",
            },
        )
        assert bad_attempt.status_code == 401
        assert "WWW-Authenticate" in bad_attempt.headers

        # 3. Valid OTP redeems once and single-use replay is rejected
        redeemed = client.post(
            "/api/v1/auth/citizen/session",
            json={
                "complaint_id": wa_complaint.complaint_id,
                "originating_channel": "whatsapp",
                "channel_user_ref": "919876543210",
                "challenge_id": ch1.json()["challenge_id"],
                "verification_code": otp1,
            },
        )
        assert redeemed.status_code == 200
        tok = redeemed.json()["access_token"]
        assert (
            client.get(
                f"/api/v1/citizen/complaints/{wa_complaint.complaint_id}",
                headers={"Authorization": f"Bearer {tok}"},
            ).status_code
            == 200
        )

        replayed = client.post(
            "/api/v1/auth/citizen/session",
            json={
                "complaint_id": wa_complaint.complaint_id,
                "originating_channel": "whatsapp",
                "channel_user_ref": "919876543210",
                "challenge_id": ch1.json()["challenge_id"],
                "verification_code": otp1,
            },
        )
        assert replayed.status_code == 401

        auth_audits = await container.audit_sink.list_entries(
            complaint_id=wa_complaint.complaint_id
        )
        auth_actions = [a.action for a in auth_audits]
        assert "citizen_challenge_issued" in auth_actions
        assert "citizen_challenge_failed" in auth_actions
        assert "citizen_session_verified" in auth_actions
        for a in auth_audits:
            if a.action.startswith("citizen_"):
                assert otp1 not in str(a.metadata)
                assert tok not in str(a.metadata)
                assert "code_hash" not in str(a.metadata)

        # 4. Expiry rejects otherwise valid OTP
        ch2 = client.post(
            "/api/v1/auth/citizen/challenge",
            json={
                "complaint_id": wa_complaint.complaint_id,
                "originating_channel": "whatsapp",
                "channel_user_ref": "919876543210",
            },
        )
        assert ch2.status_code == 200
        otp2 = _extract_otp(str(wa_transport.sent_messages[-1].body_parameters))
        clock.advance(seconds=301)
        expired = client.post(
            "/api/v1/auth/citizen/session",
            json={
                "complaint_id": wa_complaint.complaint_id,
                "originating_channel": "whatsapp",
                "channel_user_ref": "919876543210",
                "challenge_id": ch2.json()["challenge_id"],
                "verification_code": otp2,
            },
        )
        assert expired.status_code == 401

        # 5. Brute-force attempt limit invalidates challenge even if real OTP follows
        ch3 = client.post(
            "/api/v1/auth/citizen/challenge",
            json={
                "complaint_id": wa_complaint.complaint_id,
                "originating_channel": "whatsapp",
                "channel_user_ref": "919876543210",
            },
        )
        assert ch3.status_code == 200
        otp3 = _extract_otp(str(wa_transport.sent_messages[-1].body_parameters))
        for guess in ("111111", "222222", "333333"):
            assert (
                client.post(
                    "/api/v1/auth/citizen/session",
                    json={
                        "complaint_id": wa_complaint.complaint_id,
                        "originating_channel": "whatsapp",
                        "channel_user_ref": "919876543210",
                        "challenge_id": ch3.json()["challenge_id"],
                        "verification_code": guess,
                    },
                ).status_code
                == 401
            )
        locked = client.post(
            "/api/v1/auth/citizen/session",
            json={
                "complaint_id": wa_complaint.complaint_id,
                "originating_channel": "whatsapp",
                "channel_user_ref": "919876543210",
                "challenge_id": ch3.json()["challenge_id"],
                "verification_code": otp3,
            },
        )
        assert locked.status_code == 401


async def test_task1_cross_user_wrong_channel_and_rate_limiting() -> None:
    clock = FixedClock()
    sent_tg: list[tuple[str, str]] = []

    async def _capture_tg(ref: str, body: str) -> str:
        sent_tg.append((ref, body))
        return f"tg.{len(sent_tg)}"

    settings = _stage_b_settings(
        rate_limit_enabled=True,
        rate_limit_requests_per_minute=100,
        rate_limit_auth_requests_per_minute=4,
    )
    container = make_test_container(settings, clock=clock, telegram_dispatcher=_capture_tg)

    victim_c = await container.complaint_service.create_complaint(
        ComplaintCreateRequest(
            originating_channel=Channel.TELEGRAM,
            channel_user_ref="111001",
            language=Language.EN,
            category_code="hostel_dining",
            description="Victim complaint about dining hall sanitation.",
            location="Mess 1",
            urgency=UrgencyLevel.NORMAL,
            confirmed_by_submitter=True,
        )
    )
    attacker_c = await container.complaint_service.create_complaint(
        ComplaintCreateRequest(
            originating_channel=Channel.TELEGRAM,
            channel_user_ref="222002",
            language=Language.EN,
            category_code="hostel_dining",
            description="Attacker own decoy complaint to get valid challenge.",
            location="Mess 2",
            urgency=UrgencyLevel.LOW,
            confirmed_by_submitter=True,
        )
    )

    app = create_app(settings=settings, container=container)
    with TestClient(app) as client:
        # Cross-user challenge request with victim complaint + attacker user_ref fails (401)
        cross_req = client.post(
            "/api/v1/auth/citizen/challenge",
            json={
                "complaint_id": victim_c.complaint_id,
                "originating_channel": "telegram",
                "channel_user_ref": "222002",
            },
        )
        assert cross_req.status_code == 401

        # Wrong channel for victim's complaint fails (401)
        wrong_chan_chal = client.post(
            "/api/v1/auth/citizen/challenge",
            json={
                "complaint_id": victim_c.complaint_id,
                "originating_channel": "whatsapp",
                "channel_user_ref": "111001",
            },
        )
        assert wrong_chan_chal.status_code == 401

        # Attacker gets challenge for attacker_c, attempts to pair challenge_id with victim_c
        atk_chal = client.post(
            "/api/v1/auth/citizen/challenge",
            json={
                "complaint_id": attacker_c.complaint_id,
                "originating_channel": "telegram",
                "channel_user_ref": "222002",
            },
        )
        assert atk_chal.status_code == 200
        atk_otp = _extract_otp(sent_tg[-1][1])

        # Wrong complaint binding rejected
        cross_redeem = client.post(
            "/api/v1/auth/citizen/session",
            json={
                "complaint_id": victim_c.complaint_id,
                "originating_channel": "telegram",
                "channel_user_ref": "222002",
                "challenge_id": atk_chal.json()["challenge_id"],
                "verification_code": atk_otp,
            },
        )
        assert cross_redeem.status_code == 401

        # 5th auth endpoint call hits auth rate limit (429) without resetting prior auth calls
        rate_limited = client.post(
            "/api/v1/auth/citizen/session",
            json={
                "complaint_id": attacker_c.complaint_id,
                "originating_channel": "whatsapp",
                "channel_user_ref": "222002",
                "challenge_id": atk_chal.json()["challenge_id"],
                "verification_code": atk_otp,
            },
        )
        assert rate_limited.status_code == 429
        assert rate_limited.json()["code"] == "rate_limit_exceeded"


async def test_task1_missing_delivery_capability_and_db_failure_fail_closed_without_leaks(
    caplog: pytest.LogCaptureFixture,
) -> None:
    clock = FixedClock()
    caplog.set_level(logging.DEBUG, logger=APP_LOGGER_NAME)
    settings = _stage_b_settings()
    # Wire container WITHOUT telegram_dispatcher and WITHOUT whatsapp_transport
    container = make_test_container(
        settings,
        clock=clock,
        telegram_dispatcher=None,
    )
    container.notification_service._senders[NotificationChannel.TELEGRAM] = (
        TelegramNotificationSender(None)
    )
    container.notification_service._senders[NotificationChannel.WHATSAPP] = (
        WhatsAppNotificationSender(None)
    )

    c_tg = await container.complaint_service.create_complaint(
        ComplaintCreateRequest(
            originating_channel=Channel.TELEGRAM,
            channel_user_ref="tg-unconfigured",
            language=Language.EN,
            category_code="hostel_dining",
            description="Telegram complaint when dispatcher missing.",
            location="Block A",
            urgency=UrgencyLevel.NORMAL,
            confirmed_by_submitter=True,
        )
    )
    c_wa = await container.complaint_service.create_complaint(
        ComplaintCreateRequest(
            originating_channel=Channel.WHATSAPP,
            channel_user_ref="wa-unconfigured",
            language=Language.EN,
            category_code="hostel_dining",
            description="WhatsApp complaint when transport missing.",
            location="Block A",
            urgency=UrgencyLevel.NORMAL,
            confirmed_by_submitter=True,
        )
    )
    c_web = await container.complaint_service.create_complaint(
        ComplaintCreateRequest(
            originating_channel=Channel.WEB,
            channel_user_ref="web-user",
            language=Language.EN,
            category_code="hostel_dining",
            description="Web complaint has no out-of-band OTP channel.",
            location="Portal",
            urgency=UrgencyLevel.NORMAL,
            confirmed_by_submitter=True,
        )
    )

    app = create_app(settings=settings, container=container)
    with TestClient(app) as client:
        for cid, chan, uref, expected_code in (
            (c_web.complaint_id, "web", "web-user", "citizen_challenge_channel_unsupported"),
            (
                c_tg.complaint_id,
                "telegram",
                "tg-unconfigured",
                "citizen_challenge_delivery_unavailable",
            ),
            (
                c_wa.complaint_id,
                "whatsapp",
                "wa-unconfigured",
                "citizen_challenge_delivery_unavailable",
            ),
        ):
            res = client.post(
                "/api/v1/auth/citizen/challenge",
                json={
                    "complaint_id": cid,
                    "originating_channel": chan,
                    "channel_user_ref": uref,
                },
            )
            assert res.status_code == 503
            assert res.json()["code"] == expected_code
    assert isinstance(container.citizen_challenge_repository, InMemoryCitizenChallengeRepository)
    assert all(
        c.invalidated_at is not None for c in container.citizen_challenge_repository._by_id.values()
    )

    # Simulate database failure on challenge repository
    class _FailingChallengeRepo:
        async def create(self, challenge: Any) -> Any:
            raise ServiceUnavailableError(
                "Database service is temporarily unavailable.",
                code="database_unavailable",
            )

        async def invalidate_active_for_subject(self, **kwargs: Any) -> None:
            raise ServiceUnavailableError(
                "Database service is temporarily unavailable.",
                code="database_unavailable",
            )

        async def get_by_id(self, challenge_id: Any) -> Any:
            raise ServiceUnavailableError(
                "Database service is temporarily unavailable.",
                code="database_unavailable",
            )

        async def increment_failed_attempt(self, **kwargs: Any) -> Any:
            raise ServiceUnavailableError(
                "Database service is temporarily unavailable.",
                code="database_unavailable",
            )

        async def mark_consumed(self, **kwargs: Any) -> Any:
            raise ServiceUnavailableError(
                "Database service is temporarily unavailable.",
                code="database_unavailable",
            )

    sent_tg: list[str] = []

    async def _ok_tg(ref: str, body: str) -> str:
        sent_tg.append(body)
        return "tg.ok"

    db_fail_container = make_test_container(settings, clock=clock, telegram_dispatcher=_ok_tg)
    seeded = await db_fail_container.complaint_service.create_complaint(
        ComplaintCreateRequest(
            originating_channel=Channel.TELEGRAM,
            channel_user_ref="777888",
            language=Language.EN,
            category_code="hostel_dining",
            description="Complaint before DB outage hits challenge repo.",
            location="Block Z",
            urgency=UrgencyLevel.NORMAL,
            confirmed_by_submitter=True,
        )
    )
    sent_tg.clear()
    object.__setattr__(db_fail_container, "citizen_challenge_repository", _FailingChallengeRepo())
    app_db_fail = create_app(settings=settings, container=db_fail_container)
    with TestClient(app_db_fail) as client:
        fail_chal = client.post(
            "/api/v1/auth/citizen/challenge",
            json={
                "complaint_id": seeded.complaint_id,
                "originating_channel": "telegram",
                "channel_user_ref": "777888",
            },
        )
        assert fail_chal.status_code == 503
        assert fail_chal.json()["code"] == "database_unavailable"
        assert sent_tg == []  # Never dispatched an OTP when DB failed

        fail_sess = client.post(
            "/api/v1/auth/citizen/session",
            json={
                "complaint_id": seeded.complaint_id,
                "originating_channel": "telegram",
                "channel_user_ref": "777888",
                "challenge_id": str(uuid4()),
                "verification_code": "123456",
            },
        )
        assert fail_sess.status_code == 503
        assert fail_sess.json()["code"] == "database_unavailable"
        assert "123456" not in fail_sess.text
        assert "stage-b-signing-secret" not in fail_sess.text

    assert "123456" not in caplog.text
    assert "stage-b-signing-secret" not in caplog.text


# ---------------------------------------------------------------------------
# TASK 2 — Subcategory Policy Inheritance & Mapping Safety
# ---------------------------------------------------------------------------


async def test_task2_none_one_and_multiple_subcategories_sensitive_and_identity_hiding() -> None:
    clock = FixedClock()
    settings = _stage_b_settings()
    container = make_test_container(settings, clock=clock)

    md = await container.master_data_service.validate_or_import(
        MasterDataImportRequest(
            departments_csv=(
                "department_code,department_name,description,jurisdiction,taluka,is_active\n"
                "dept_water,Water Works,Water supply maintenance,Pune District,,true\n"
                "dept_hostel,Hostel Ops,General hostel operations,Pune District,,true\n"
                "dept_icc,Internal Safety Cell,Confidential committee,Pune District,,true\n"
            ),
            categories_csv=(
                "category_code,category_name,subcategory_code,subcategory_name,department_code,"
                "description,is_sensitive,requires_identity_hiding,requires_human_review,"
                "auto_resolution_allowed,default_sla_days,is_active\n"
                # 1. Category with NO subcategories
                "water_supply,Water Supply,,,dept_water,"
                "Routine water without subcategories,false,false,false,true,5,true\n"
                # 2. Category with ONE sensitive & identity-hiding subcategory
                "campus_safety,Campus Safety,harassment_single,Harassment Report,dept_icc,"
                "Single sensitive subcategory,true,true,true,false,2,true\n"
                # 3. Category with MULTIPLE subcategories (mixed routine + sensitive)
                "hostel_welfare,Hostel Welfare,mess_quality,Mess Quality,dept_hostel,"
                "Routine dining quality,false,false,false,true,4,true\n"
                "hostel_welfare,Hostel Welfare,ragging_incident,Ragging Incident,dept_icc,"
                "Confidential ragging report,true,true,true,false,1,true\n"
            ),
            mappings_csv=(
                "category_code,subcategory_code,department_code,jurisdiction,taluka,priority,"
                "is_primary,is_active\n"
                "water_supply,,dept_water,Pune District,,1,true,true\n"
                "campus_safety,harassment_single,dept_icc,Pune District,,1,true,true\n"
                "hostel_welfare,mess_quality,dept_hostel,Pune District,,1,true,true\n"
                "hostel_welfare,ragging_incident,dept_icc,Pune District,,1,true,true\n"
            ),
            source_version="task2-v1",
            dry_run=False,
        ),
        actor_id="ADM-STAGE-B",
    )
    assert md.valid is True

    # A. Category with NO subcategories
    opt_none = await container.complaint_service.resolve_category("water_supply")
    assert opt_none is not None
    assert opt_none.code == "water_supply"
    assert opt_none.subcategory_code is None

    c_none = await container.complaint_service.create_complaint(
        ComplaintCreateRequest(
            originating_channel=Channel.TELEGRAM,
            channel_user_ref="user-no-sub-9901",
            language=Language.EN,
            category_code="water_supply",
            description="Water tap leaking near hostel corridor.",
            location="Corridor 2",
            urgency=UrgencyLevel.LOW,
            confirmed_by_submitter=True,
        )
    )
    dec_none = (
        await container.policy_repository.list_decisions_for_complaint(c_none.complaint_id, limit=1)
    )[0]
    assert dec_none.category_code == "water_supply"
    assert dec_none.subcategory_code is None
    assert dec_none.sensitive is False
    assert dec_none.identity_hiding_required is False
    assert dec_none.selected_department is not None
    assert dec_none.selected_department.department_code == "dept_water"

    # B. Category with ONE subcategory -> resolved subcategory MUST reach PolicyService & audit!
    opt_single = await container.complaint_service.resolve_category("campus_safety")
    assert opt_single is not None
    assert opt_single.code == "campus_safety"
    assert opt_single.subcategory_code == "harassment_single"

    c_single = await container.complaint_service.create_complaint(
        ComplaintCreateRequest(
            originating_channel=Channel.TELEGRAM,
            channel_user_ref="reporter-secret-8844",
            language=Language.EN,
            category_code="campus_safety",
            description="Confidential harassment incident reported on campus.",
            location="Block B",
            urgency=UrgencyLevel.URGENT,
            confirmed_by_submitter=True,
        )
    )
    dec_single = (
        await container.policy_repository.list_decisions_for_complaint(
            c_single.complaint_id, limit=1
        )
    )[0]
    assert dec_single.category_code == "campus_safety"
    assert dec_single.subcategory_code == "harassment_single"
    assert dec_single.sensitive is True
    assert dec_single.identity_hiding_required is True
    assert dec_single.identity_protection_applied is True
    assert dec_single.requires_human_review is True
    assert dec_single.auto_resolution_allowed is False
    assert PolicyAction.MASK_IDENTITY in dec_single.permitted_actions
    assert PolicyAction.AUTO_CLOSE_COMPLAINT in dec_single.blocked_actions
    assert PolicyAction.ALLOW_AUTO_RESOLUTION in dec_single.blocked_actions
    assert dec_single.protected_identity_preview == "******************44"
    assert c_single.status == ComplaintStatus.AWAITING_REVIEW

    audits_single = await container.audit_sink.list_entries(complaint_id=c_single.complaint_id)
    pol_audit = next(a for a in audits_single if a.action == "policy_evaluated")
    assert pol_audit.metadata["subcategory_code"] == "harassment_single"
    assert pol_audit.metadata["sensitive"] is True
    assert pol_audit.metadata["identity_hiding_required"] is True
    assert "reporter-secret-8844" not in str(pol_audit.metadata)

    # Workflow service also reflects sensitivity & masks reporter ref
    detail = await container.complaint_workflow_service.get_staff_complaint_detail(
        ActorContext(actor_id="ADM-1", role=Role.ADMIN),
        c_single.complaint_id,
        include_rag=False,
    )
    assert "reporter-secret-8844" not in detail.masked_reporter_ref
    assert detail.policy_decisions[0].identity_hiding_required is True

    # C. Bare subcategory code passed directly as category_code resolves cleanly
    c_bare_sub = await container.complaint_service.create_complaint(
        ComplaintCreateRequest(
            originating_channel=Channel.WHATSAPP,
            channel_user_ref="wa-bare-sub-7711",
            language=Language.EN,
            category_code="ragging_incident",
            description="Anonymous ragging report using bare subcategory code.",
            location="Wing C",
            urgency=UrgencyLevel.URGENT,
            confirmed_by_submitter=True,
        )
    )
    assert c_bare_sub.category_code == "hostel_welfare"
    dec_bare = (
        await container.policy_repository.list_decisions_for_complaint(
            c_bare_sub.complaint_id, limit=1
        )
    )[0]
    assert dec_bare.subcategory_code == "ragging_incident"
    assert dec_bare.sensitive is True
    assert dec_bare.identity_hiding_required is True
    assert dec_bare.requires_human_review is True
    assert dec_bare.auto_resolution_allowed is False
    assert dec_bare.selected_department is not None
    assert dec_bare.selected_department.department_code == "dept_icc"

    # D. Multiple subcategories with explicit routine subcategory keeps routine routing
    c_multi_explicit = await container.complaint_service.create_complaint(
        ComplaintCreateRequest(
            originating_channel=Channel.TELEGRAM,
            channel_user_ref="stu-routine-5522",
            language=Language.EN,
            category_code="hostel_welfare",
            subcategory_code="mess_quality",
            description="Dining hall food temperature was cold at dinner.",
            location="Mess A",
            urgency=UrgencyLevel.LOW,
            confirmed_by_submitter=True,
        )
    )
    dec_explicit = (
        await container.policy_repository.list_decisions_for_complaint(
            c_multi_explicit.complaint_id, limit=1
        )
    )[0]
    assert dec_explicit.subcategory_code == "mess_quality"
    assert dec_explicit.sensitive is False
    assert dec_explicit.selected_department is not None
    assert dec_explicit.selected_department.department_code == "dept_hostel"

    # E. Multiple subcategories with subcategory omitted conservatively inherits sensitive/hiding
    # AND treats conflicting department targets as ambiguous (fails closed to human review)
    c_multi_omitted = await container.complaint_service.create_complaint(
        ComplaintCreateRequest(
            originating_channel=Channel.TELEGRAM,
            channel_user_ref="stu-omitted-3344",
            language=Language.EN,
            category_code="hostel_welfare",
            description="Welfare issue where specific subcategory was not selected.",
            location="Hostel 1",
            urgency=UrgencyLevel.HIGH,
            confirmed_by_submitter=True,
        )
    )
    dec_omitted = (
        await container.policy_repository.list_decisions_for_complaint(
            c_multi_omitted.complaint_id, limit=1
        )
    )[0]
    assert dec_omitted.subcategory_code is None
    assert dec_omitted.sensitive is True
    assert dec_omitted.identity_hiding_required is True
    assert dec_omitted.requires_human_review is True
    assert dec_omitted.auto_resolution_allowed is False
    assert dec_omitted.selected_department is None
    assert PolicyAction.AUTO_ROUTE_DEPARTMENT in dec_omitted.blocked_actions

    # F. Parent empty-subcategory row + sensitive subcategory MUST NOT lose sensitive posture!
    now = clock.now_utc()
    await container.master_data_repository.apply_import_batch(
        departments=(),
        categories=(
            GrievanceCategoryRecord(
                id=uuid4(),
                category_code="hostel_welfare",
                category_name="Hostel Welfare",
                subcategory_code=None,
                subcategory_name=None,
                is_sensitive=False,
                requires_identity_hiding=False,
                requires_human_review=False,
                auto_resolution_allowed=True,
                default_sla_days=7,
                is_active=True,
                source_version="parent-override-test",
                created_at=now,
                updated_at=now,
            ),
        ),
        mappings=(),
        update_strategy="overwrite",
        now=now,
    )
    dec_parent_plus_sens = await container.policy_service.evaluate(
        PolicyEvaluationInput(
            category_code="hostel_welfare",
            subcategory_code=None,
            jurisdiction="Pune District",
            classification_confidence=0.98,
        )
    )
    assert dec_parent_plus_sens.sensitive is True
    assert dec_parent_plus_sens.identity_hiding_required is True
    assert dec_parent_plus_sens.requires_human_review is True
    assert dec_parent_plus_sens.auto_resolution_allowed is False


async def test_task2_missing_and_ambiguous_mappings_fail_closed_safely() -> None:
    clock = FixedClock()
    now = clock.now_utc()
    settings = _stage_b_settings()
    container = make_test_container(settings, clock=clock)

    cat_unmapped = GrievanceCategoryRecord(
        id=uuid4(),
        category_code="unmapped_cat",
        category_name="Unmapped Category",
        subcategory_code="sub_missing_map",
        subcategory_name="Missing Mapping",
        is_sensitive=False,
        requires_identity_hiding=False,
        requires_human_review=False,
        auto_resolution_allowed=True,
        default_sla_days=5,
        is_active=True,
        source_version="v-ambig",
        created_at=now,
        updated_at=now,
    )
    dept_a = DepartmentRecord(
        id=uuid4(),
        department_code="dept_alpha",
        department_name="Alpha Department",
        jurisdiction="Pune District",
        is_active=True,
        source_version="v-ambig",
        created_at=now,
        updated_at=now,
    )
    dept_b = DepartmentRecord(
        id=uuid4(),
        department_code="dept_beta",
        department_name="Beta Department",
        jurisdiction="Pune District",
        is_active=True,
        source_version="v-ambig",
        created_at=now,
        updated_at=now,
    )
    cat_tied_prio = GrievanceCategoryRecord(
        id=uuid4(),
        category_code="tied_category",
        category_name="Tied Category",
        subcategory_code="tied_sub",
        subcategory_name="Tied Priority Sub",
        is_sensitive=False,
        requires_identity_hiding=False,
        requires_human_review=False,
        auto_resolution_allowed=True,
        default_sla_days=4,
        is_active=True,
        source_version="v-ambig",
        created_at=now,
        updated_at=now,
    )
    cat_ambig_sub_a = GrievanceCategoryRecord(
        id=uuid4(),
        category_code="shared_parent_one",
        category_name="Parent One",
        subcategory_code="shared_sub",
        subcategory_name="Shared Sub",
        is_sensitive=False,
        requires_identity_hiding=False,
        requires_human_review=False,
        auto_resolution_allowed=True,
        default_sla_days=4,
        is_active=True,
        source_version="v-ambig",
        created_at=now,
        updated_at=now,
    )
    cat_ambig_sub_b = GrievanceCategoryRecord(
        id=uuid4(),
        category_code="shared_parent_two",
        category_name="Parent Two",
        subcategory_code="shared_sub",
        subcategory_name="Shared Sub",
        is_sensitive=True,
        requires_identity_hiding=True,
        requires_human_review=True,
        auto_resolution_allowed=False,
        default_sla_days=2,
        is_active=True,
        source_version="v-ambig",
        created_at=now,
        updated_at=now,
    )

    await container.master_data_repository.apply_import_batch(
        departments=(dept_a, dept_b),
        categories=(cat_unmapped, cat_tied_prio, cat_ambig_sub_a, cat_ambig_sub_b),
        mappings=(
            # Equal non-primary priority mappings on cat_tied_prio -> ambiguous!
            CategoryDepartmentMappingRecord(
                id=uuid4(),
                category_id=cat_tied_prio.id,
                department_id=dept_a.id,
                category_code="tied_category",
                subcategory_code="tied_sub",
                department_code="dept_alpha",
                priority=10,
                is_primary=False,
                is_active=True,
                source_version="v-ambig",
                created_at=now,
                updated_at=now,
            ),
            CategoryDepartmentMappingRecord(
                id=uuid4(),
                category_id=cat_tied_prio.id,
                department_id=dept_b.id,
                category_code="tied_category",
                subcategory_code="tied_sub",
                department_code="dept_beta",
                priority=10,
                is_primary=False,
                is_active=True,
                source_version="v-ambig",
                created_at=now,
                updated_at=now,
            ),
        ),
        update_strategy="overwrite",
        now=now,
    )

    # 1. Missing category mapping creates complaint safely in AWAITING_REVIEW without guessing dept
    c_missing_map = await container.complaint_service.create_complaint(
        ComplaintCreateRequest(
            originating_channel=Channel.TELEGRAM,
            channel_user_ref="user-unmapped-1",
            language=Language.EN,
            category_code="unmapped_cat",
            description="Valid grievance whose category has no mapped department.",
            location="Main Gate",
            urgency=UrgencyLevel.NORMAL,
            confirmed_by_submitter=True,
        )
    )
    assert c_missing_map.status == ComplaintStatus.AWAITING_REVIEW
    assert c_missing_map.assigned_department_code is None
    dec_missing = (
        await container.policy_repository.list_decisions_for_complaint(
            c_missing_map.complaint_id, limit=1
        )
    )[0]
    assert dec_missing.subcategory_code == "sub_missing_map"
    assert dec_missing.selected_department is None
    assert dec_missing.requires_human_review is True
    assert dec_missing.auto_resolution_allowed is False
    assert PolicyAction.AUTO_ROUTE_DEPARTMENT in dec_missing.blocked_actions

    # 2. Ambiguous tied-priority category mapping fails closed cleanly even with high confidence
    c_tied = await container.complaint_service.create_complaint(
        ComplaintCreateRequest(
            originating_channel=Channel.TELEGRAM,
            channel_user_ref="user-tied-1",
            language=Language.EN,
            category_code="tied_category",
            description="Complaint with tied ambiguous department priorities.",
            location="Admin Wing",
            urgency=UrgencyLevel.NORMAL,
            confirmed_by_submitter=True,
        )
    )
    assert c_tied.status == ComplaintStatus.AWAITING_REVIEW
    assert c_tied.assigned_department_code is None

    dec_tied_direct = await container.policy_service.evaluate(
        PolicyEvaluationInput(
            category_code="tied_category",
            subcategory_code="tied_sub",
            jurisdiction="Pune District",
            classification_confidence=0.99,
        )
    )
    assert dec_tied_direct.selected_department is None
    assert {c.department_code for c in dec_tied_direct.department_candidates} == {
        "dept_alpha",
        "dept_beta",
    }
    assert dec_tied_direct.requires_human_review is True
    assert dec_tied_direct.auto_resolution_allowed is False
    assert PolicyAction.AUTO_ROUTE_DEPARTMENT in dec_tied_direct.blocked_actions
    assert PolicyAction.ALLOW_AUTO_RESOLUTION in dec_tied_direct.blocked_actions
    assert PolicyAction.AUTO_CLOSE_COMPLAINT in dec_tied_direct.blocked_actions
    assert any("ambiguous" in r for r in dec_tied_direct.decision_reasons)

    # 3. Ambiguous bare subcategory code (shared across 2 parent categories) fails closed
    assert await container.complaint_service.resolve_category("shared_sub") is None
    with pytest.raises(ValidationAppError, match="Unsupported"):
        await container.complaint_service.create_complaint(
            ComplaintCreateRequest(
                originating_channel=Channel.TELEGRAM,
                channel_user_ref="user-ambig-sub",
                language=Language.EN,
                category_code="shared_sub",
                description="Bare ambiguous subcategory code without parent category.",
                location="Wing A",
                urgency=UrgencyLevel.NORMAL,
                confirmed_by_submitter=True,
            )
        )

    # Disambiguated parent + subcategory pair succeeds cleanly
    opt_disambiguated = await container.complaint_service.resolve_category(
        "shared_parent_two",
        subcategory_code="shared_sub",
    )
    assert opt_disambiguated is not None
    assert opt_disambiguated.code == "shared_parent_two"
    assert opt_disambiguated.subcategory_code == "shared_sub"
