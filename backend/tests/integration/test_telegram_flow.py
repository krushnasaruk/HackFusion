"""End-to-end integration tests simulating Telegram updates through the backend."""

from __future__ import annotations

import re
from typing import Any

import pytest
from fastapi.testclient import TestClient

from app.channels.telegram.adapter import TelegramBotAdapter
from app.channels.telegram.handlers import OutgoingTelegramAction
from app.core.config import Settings
from app.core.security import ActorContext
from app.main import create_app
from app.models.enums import Channel, ComplaintStatus, Language, Role, UrgencyLevel
from tests.conftest import FixedClock, StubAuthVerifier, make_test_container

pytestmark = pytest.mark.integration


class RecordingReplySender:
    """Mock Telegram reply sender capturing outbound bot messages without network calls."""

    def __init__(self) -> None:
        self.sent: list[tuple[OutgoingTelegramAction, str | None]] = []

    async def send_actions(
        self,
        actions: tuple[OutgoingTelegramAction, ...],
        *,
        callback_query_id: str | None = None,
    ) -> None:
        for action in actions:
            self.sent.append((action, callback_query_id))


def _message_update(
    update_id: int,
    *,
    user_id: int,
    chat_id: int,
    text: str,
) -> dict[str, Any]:
    return {
        "update_id": update_id,
        "message": {
            "message_id": update_id,
            "date": 1796299200,
            "chat": {"id": chat_id, "type": "private"},
            "from": {"id": user_id, "is_bot": False, "first_name": "Student"},
            "text": text,
        },
    }


def _callback_update(
    update_id: int,
    *,
    user_id: int,
    chat_id: int,
    data: str,
) -> dict[str, Any]:
    return {
        "update_id": update_id,
        "callback_query": {
            "id": f"cb-{update_id}",
            "from": {"id": user_id, "is_bot": False, "first_name": "Student"},
            "message": {
                "message_id": update_id - 1,
                "date": 1796299200,
                "chat": {"id": chat_id, "type": "private"},
                "text": "prompt",
            },
            "chat_instance": "inst-1",
            "data": data,
        },
    }


async def test_complete_marathi_telegram_submission_and_backend_verification(
    test_settings: Settings,
    fixed_clock: FixedClock,
) -> None:
    verifier = StubAuthVerifier(
        {"officer-token": ActorContext(actor_id="off-1", role=Role.OFFICER)}
    )
    container = make_test_container(
        test_settings,
        clock=fixed_clock,
        auth_verifier=verifier,
    )
    reply_sender = RecordingReplySender()
    adapter = TelegramBotAdapter(
        handler=container.telegram_handler,
        bot_token=None,
        reply_sender=reply_sender,
    )

    uid = 50506060
    cid = 50506060

    # 1. Start bot
    await adapter.process_raw_payload(
        _message_update(1, user_id=uid, chat_id=cid, text="/start"),
        deliver_replies=True,
    )
    assert (
        "Welcome to TakrarSetu, the Nanded district grievance portal."
        in reply_sender.sent[-1][0].text
    )

    # 2. Select Marathi
    await adapter.process_raw_payload(
        _callback_update(2, user_id=uid, chat_id=cid, data="lang:mr"),
        deliver_replies=True,
    )
    assert "मराठी भाषा निवडली आहे" in reply_sender.sent[-1][0].text

    # 3. Submit grievance description
    grievance_text = "Block B laboratory electrical sockets are sparking during practicals."
    await adapter.process_raw_payload(
        _message_update(3, user_id=uid, chat_id=cid, text=grievance_text),
        deliver_replies=True,
    )
    assert "तक्रारीची श्रेणी निवडा" in reply_sender.sent[-1][0].text

    # 4. Select category
    await adapter.process_raw_payload(
        _callback_update(4, user_id=uid, chat_id=cid, data="cat:facilities_maintenance"),
        deliver_replies=True,
    )
    assert "शिवाजी नगर, नांदेड तालुका" in reply_sender.sent[-1][0].text

    # 5. Enter location
    await adapter.process_raw_payload(
        _message_update(5, user_id=uid, chat_id=cid, text="Block B, Laboratory 2"),
        deliver_replies=True,
    )
    assert "तातडीची पातळी" in reply_sender.sent[-1][0].text

    # 6. Select urgency
    await adapter.process_raw_payload(
        _callback_update(6, user_id=uid, chat_id=cid, data="urg:high"),
        deliver_replies=True,
    )
    # 7. Review card in Marathi
    review_action = reply_sender.sent[-1][0]
    assert "पडताळणी करा" in review_action.text
    assert "मराठी (Marathi)" in review_action.text
    assert "सुविधा व देखभाल" in review_action.text
    assert "Block B, Laboratory 2" in review_action.text
    assert grievance_text in review_action.text

    # 8. Confirm submission (+ repeated tap check)
    await adapter.process_raw_payload(
        _callback_update(7, user_id=uid, chat_id=cid, data="action:confirm"),
        deliver_replies=True,
    )
    # 9. Receive complaint ID & confirmation
    confirm_text = reply_sender.sent[-1][0].text
    match = re.search(r"HF-\d{4}-[23456789ABCDEFGHJKMNPQRSTUVWXYZ]{8}", confirm_text)
    assert match is not None
    complaint_id = match.group(0)
    assert "यशस्वीरित्या नोंदवली" in confirm_text

    # 10. Retrieve complaint status via Telegram /status
    await adapter.process_raw_payload(
        _message_update(8, user_id=uid, chat_id=cid, text="/status"),
        deliver_replies=True,
    )
    status_list_text = reply_sender.sent[-1][0].text
    assert complaint_id in status_list_text
    assert "संस्थात्मक पुनरावलोकनाच्या प्रतीक्षेत" in status_list_text

    await adapter.process_raw_payload(
        _message_update(9, user_id=uid, chat_id=cid, text=f"/status {complaint_id}"),
        deliver_replies=True,
    )
    assert complaint_id in reply_sender.sent[-1][0].text

    # 11. Verify the exact same complaint exists in the backend service & FastAPI API
    backend_record = await container.complaint_service.get_status_for_channel_user(
        complaint_id=complaint_id,
        originating_channel=Channel.TELEGRAM,
        channel_user_ref=str(uid),
    )
    assert backend_record.complaint_id == complaint_id
    assert backend_record.originating_channel == Channel.TELEGRAM
    assert backend_record.channel_identity_verified is False
    assert backend_record.language == Language.MR
    assert backend_record.category_code == "facilities_maintenance"
    assert backend_record.location == "Block B, Laboratory 2"
    assert backend_record.urgency == UrgencyLevel.HIGH
    assert backend_record.status == ComplaintStatus.AWAITING_REVIEW

    app = create_app(settings=test_settings, container=container)
    with TestClient(app) as client:
        api_res = client.get(
            f"/api/v1/complaints/{complaint_id}"
            f"?originating_channel=telegram&channel_user_ref={uid}",
            headers={"Authorization": "Bearer officer-token"},
        )
    assert api_res.status_code == 200
    assert api_res.json()["complaint_id"] == complaint_id
    assert api_res.json()["status"] == "awaiting_review"


def test_telegram_webhook_endpoint_enforces_secret_and_processes_updates(
    fixed_clock: FixedClock,
) -> None:
    unconfigured_settings = Settings.for_testing(telegram_webhook_secret=None)
    unconfigured_app = create_app(settings=unconfigured_settings)
    with TestClient(unconfigured_app) as client:
        unconf_res = client.post(
            "/api/v1/channels/telegram/webhook",
            json=_message_update(1, user_id=99, chat_id=99, text="/start"),
        )
        assert unconf_res.status_code == 503

    configured_settings = Settings.for_testing(
        telegram_webhook_secret="webhook-secret-xyz",
    )
    container = make_test_container(configured_settings, clock=fixed_clock)
    app = create_app(settings=configured_settings, container=container)

    with TestClient(app) as client:
        bad_secret = client.post(
            "/api/v1/channels/telegram/webhook",
            headers={"X-Telegram-Bot-Api-Secret-Token": "wrong-secret"},
            json=_message_update(1, user_id=99, chat_id=99, text="/start"),
        )
        assert bad_secret.status_code == 401

        good_res = client.post(
            "/api/v1/channels/telegram/webhook",
            headers={"X-Telegram-Bot-Api-Secret-Token": "webhook-secret-xyz"},
            json=_message_update(1, user_id=99, chat_id=99, text="/start"),
        )
        assert good_res.status_code == 200
        assert good_res.json() == {"accepted": True, "actions_generated": 1}


def test_ptb_application_builder_registers_handlers_without_network(
    fixed_clock: FixedClock,
) -> None:
    settings = Settings.for_testing(
        telegram_bot_token="123456:FAKE_TOKEN_FOR_HANDLER_REGISTRATION",
    )
    container = make_test_container(settings, clock=fixed_clock)
    ptb_app = container.telegram_adapter.build_ptb_application()
    assert len(ptb_app.handlers[0]) == 8  # start, triage, cancel, help, status, language, cb, msg
