"""Security and privacy tests for Telegram intake, logging, and token safety."""

from __future__ import annotations

import importlib
import logging
import os
import subprocess
import sys
from pathlib import Path

import pytest

from app.channels.telegram.adapter import TelegramBotAdapter
from app.channels.telegram.conversation import InMemoryConversationStore
from app.channels.telegram.handlers import (
    IncomingTelegramEvent,
    IncomingTelegramEventType,
    TelegramUpdateHandler,
)
from app.core.config import Settings
from app.core.errors import AuthorizationError, ValidationAppError
from app.core.logging import JsonLogFormatter, scrub_secret_patterns
from app.infrastructure.audit import InMemoryAuditSink
from app.infrastructure.complaint_repository import InMemoryComplaintRepository
from app.models.enums import Channel, Language, UrgencyLevel
from app.schemas.complaint import ComplaintCreateRequest
from app.services.complaint_service import ComplaintService
from tests.conftest import FixedClock

pytestmark = pytest.mark.unit


async def test_cross_user_status_access_denied_in_service_and_telegram() -> None:
    clock = FixedClock()
    settings = Settings.for_testing()
    service = ComplaintService(
        repository=InMemoryComplaintRepository(),
        audit_sink=InMemoryAuditSink(),
        clock=clock,
        settings=settings,
    )
    handler = TelegramUpdateHandler(
        complaint_service=service,
        conversation_store=InMemoryConversationStore(),
        clock=clock,
        settings=settings,
    )

    user_a_record = await service.create_complaint(
        ComplaintCreateRequest(
            originating_channel=Channel.TELEGRAM,
            channel_user_ref="111111111",
            language=Language.EN,
            category_code="other_general",
            description="Private grievance belonging solely to user A.",
            location="Building A",
            urgency=UrgencyLevel.NORMAL,
            confirmed_by_submitter=True,
        )
    )

    with pytest.raises(AuthorizationError):
        await service.get_status_for_channel_user(
            complaint_id=user_a_record.complaint_id,
            originating_channel=Channel.TELEGRAM,
            channel_user_ref="222222222",
        )

    # User B listing /status sees empty list
    list_b = await handler.handle_event(
        IncomingTelegramEvent(
            user_key="222222222",
            chat_id="222222222",
            event_type=IncomingTelegramEventType.COMMAND,
            command="status",
        )
    )
    assert "have not submitted any complaints" in list_b[0].text

    # User B querying User A's exact ID receives safe non-enumerable denial
    lookup_b = await handler.handle_event(
        IncomingTelegramEvent(
            user_key="222222222",
            chat_id="222222222",
            event_type=IncomingTelegramEventType.COMMAND,
            command="status",
            command_args=user_a_record.complaint_id,
        )
    )
    assert "not found or you do not have permission" in lookup_b[0].text
    assert "Private grievance" not in lookup_b[0].text


async def test_logs_mask_identifiers_and_never_log_description_or_token(
    caplog: pytest.LogCaptureFixture,
) -> None:
    fake_token = "123456789:AAH_FAKE_SECRET_TOKEN_XYZ_987654321"
    secret_description = "SENSITIVE_DESCRIPTION_NEVER_APPEARS_IN_LOGS_42"
    raw_user_id = "9988776655"

    settings = Settings.for_testing(telegram_bot_token=fake_token)
    assert fake_token not in repr(settings)
    assert fake_token not in str(settings)

    clock = FixedClock()
    service = ComplaintService(
        repository=InMemoryComplaintRepository(),
        audit_sink=InMemoryAuditSink(),
        clock=clock,
        settings=settings,
    )
    handler = TelegramUpdateHandler(
        complaint_service=service,
        conversation_store=InMemoryConversationStore(),
        clock=clock,
        settings=settings,
    )

    with caplog.at_level(logging.INFO, logger="hackfusion"):
        await handler.handle_event(
            IncomingTelegramEvent(
                user_key=raw_user_id,
                chat_id=raw_user_id,
                event_type=IncomingTelegramEventType.COMMAND,
                command="start",
            )
        )
        await service.create_complaint(
            ComplaintCreateRequest(
                originating_channel=Channel.TELEGRAM,
                channel_user_ref=raw_user_id,
                language=Language.EN,
                category_code="other_general",
                description=secret_description,
                location="Block B",
                urgency=UrgencyLevel.LOW,
                confirmed_by_submitter=True,
            )
        )

    all_log_text = caplog.text + " ".join(str(getattr(r, "context", "")) for r in caplog.records)
    assert raw_user_id not in all_log_text
    assert secret_description not in all_log_text
    assert fake_token not in all_log_text
    assert "******6655" in all_log_text


def test_telegram_token_scrubbed_from_urls_and_missing_token_fails_safely() -> None:
    fake_url = "POST https://api.telegram.org/bot123456789:AAH_SECRET_TOKEN_ABC123456789/getMe"
    scrubbed = scrub_secret_patterns(fake_url)
    assert "AAH_SECRET_TOKEN_ABC123456789" not in scrubbed
    assert "bot[REDACTED]" in scrubbed

    formatter = JsonLogFormatter()
    record = logging.LogRecord(
        name="hackfusion.test",
        level=logging.ERROR,
        pathname=__file__,
        lineno=1,
        msg=fake_url,
        args=(),
        exc_info=None,
    )
    formatted = formatter.format(record)
    assert "AAH_SECRET_TOKEN_ABC123456789" not in formatted

    settings = Settings.for_testing(telegram_bot_token=None)
    adapter = TelegramBotAdapter(
        handler=TelegramUpdateHandler(
            complaint_service=ComplaintService(
                repository=InMemoryComplaintRepository(),
                audit_sink=InMemoryAuditSink(),
                clock=FixedClock(),
                settings=settings,
            ),
            conversation_store=InMemoryConversationStore(),
            clock=FixedClock(),
            settings=settings,
        ),
        bot_token=settings.telegram_bot_token,
    )
    with pytest.raises(ValidationAppError, match="TELEGRAM_BOT_TOKEN is missing"):
        adapter.require_bot_token()


async def test_html_injection_escaped_and_internal_errors_hidden_from_telegram_user() -> None:
    class BrokenComplaintService(ComplaintService):
        async def create_complaint(  # type: ignore[override]
            self,
            payload: ComplaintCreateRequest,
            *,
            request_id: str | None = None,
        ) -> None:
            raise RuntimeError("INTERNAL_DATABASE_SECRET_STRING")

    clock = FixedClock()
    settings = Settings.for_testing()
    broken_service = BrokenComplaintService(
        repository=InMemoryComplaintRepository(),
        audit_sink=InMemoryAuditSink(),
        clock=clock,
        settings=settings,
    )
    handler = TelegramUpdateHandler(
        complaint_service=broken_service,
        conversation_store=InMemoryConversationStore(),
        clock=clock,
        settings=settings,
    )

    await handler.handle_event(
        IncomingTelegramEvent(
            user_key="333",
            chat_id="333",
            event_type=IncomingTelegramEventType.COMMAND,
            command="start",
        )
    )
    await handler.handle_event(
        IncomingTelegramEvent(
            user_key="333",
            chat_id="333",
            event_type=IncomingTelegramEventType.CALLBACK,
            callback_data="lang:en",
        )
    )
    await handler.handle_event(
        IncomingTelegramEvent(
            user_key="333",
            chat_id="333",
            event_type=IncomingTelegramEventType.TEXT,
            text="<script>alert('xss')</script> water leak in building",
        )
    )
    await handler.handle_event(
        IncomingTelegramEvent(
            user_key="333",
            chat_id="333",
            event_type=IncomingTelegramEventType.CALLBACK,
            callback_data="cat:facilities_maintenance",
        )
    )
    await handler.handle_event(
        IncomingTelegramEvent(
            user_key="333",
            chat_id="333",
            event_type=IncomingTelegramEventType.TEXT,
            text="<b>Library</b>",
        )
    )
    review = await handler.handle_event(
        IncomingTelegramEvent(
            user_key="333",
            chat_id="333",
            event_type=IncomingTelegramEventType.CALLBACK,
            callback_data="urg:high",
        )
    )
    assert "<script>" not in review[0].text
    assert "&lt;script&gt;" in review[0].text

    crash_reply = await handler.handle_event(
        IncomingTelegramEvent(
            user_key="333",
            chat_id="333",
            event_type=IncomingTelegramEventType.CALLBACK,
            callback_data="action:confirm",
        )
    )
    assert "INTERNAL_DATABASE_SECRET_STRING" not in crash_reply[0].text
    assert "unexpected error" in crash_reply[0].text.lower()


def test_telegram_modules_have_no_import_time_side_effects() -> None:
    for mod_name in (
        "app.channels.telegram",
        "app.channels.telegram.conversation",
        "app.channels.telegram.messages",
        "app.channels.telegram.keyboards",
        "app.channels.telegram.handlers",
        "app.channels.telegram.adapter",
        "app.channels.telegram.router",
        "app.channels.telegram.polling",
    ):
        module = importlib.import_module(mod_name)
        assert module is not None


def test_polling_entrypoint_exits_safely_when_token_missing() -> None:
    backend_dir = Path(__file__).resolve().parents[2]
    env = os.environ.copy()
    env["PYTHONPATH"] = os.pathsep.join(
        [
            str(backend_dir / ".venv" / "Lib" / "site-packages"),
            str(backend_dir / ".venv" / "site-packages"),
            str(backend_dir),
        ]
    )
    env["TELEGRAM_BOT_TOKEN"] = ""
    proc = subprocess.run(
        [sys.executable, "-m", "app.channels.telegram.polling"],
        cwd=str(backend_dir),
        capture_output=True,
        text=True,
        env=env,
        check=False,
    )
    assert proc.returncode == 1
    assert "TELEGRAM_BOT_TOKEN is missing" in proc.stderr


async def test_expired_callback_ack_does_not_suppress_completion_message() -> None:
    from telegram.error import BadRequest

    from app.channels.telegram.adapter import PTBBotReplySender
    from app.channels.telegram.handlers import OutgoingTelegramAction

    sent_messages: list[tuple[int, str]] = []

    class _FakeBot:
        async def answer_callback_query(
            self,
            *,
            callback_query_id: str,
            text: str | None = None,
        ) -> bool:
            _ = (callback_query_id, text)
            raise BadRequest("Query is too old and response timeout expired")

        async def send_message(
            self,
            *,
            chat_id: int,
            text: str,
            parse_mode: str | None = None,
            reply_markup: object = None,
        ) -> None:
            _ = (parse_mode, reply_markup)
            sent_messages.append((chat_id, text))

    sender = PTBBotReplySender(_FakeBot())  # type: ignore[arg-type]
    await sender.send_actions(
        (
            OutgoingTelegramAction(
                chat_id="123456",
                text="<b>Grievance submitted successfully.</b>",
                callback_answer_text="Confirmed",
            ),
        ),
        callback_query_id="expired-cb-1",
    )

    assert sent_messages == [(123456, "<b>Grievance submitted successfully.</b>")]
