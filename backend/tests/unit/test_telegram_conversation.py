"""Unit tests for the Telegram guided conversation state machine."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest

from app.channels.telegram.conversation import (
    ConversationState,
    InMemoryConversationStore,
    assert_valid_transition,
)
from app.channels.telegram.handlers import (
    IncomingTelegramEvent,
    IncomingTelegramEventType,
    TelegramUpdateHandler,
)
from app.core.config import Settings
from app.core.errors import ValidationAppError
from app.infrastructure.audit import InMemoryAuditSink
from app.infrastructure.complaint_repository import InMemoryComplaintRepository
from app.models.enums import Channel, Language
from app.services.complaint_service import ComplaintService

pytestmark = pytest.mark.unit


class MutableClock:
    """Test clock allowing controlled time advancement for expiry tests."""

    def __init__(self, start: datetime | None = None) -> None:
        self.current = start or datetime(2026, 12, 3, 12, 0, 0, tzinfo=UTC)

    def now_utc(self) -> datetime:
        return self.current

    def advance(self, seconds: int) -> None:
        self.current = self.current + timedelta(seconds=seconds)


def _make_handler(
    *,
    clock: MutableClock | None = None,
    ttl_seconds: int = 1800,
) -> tuple[
    TelegramUpdateHandler,
    InMemoryConversationStore,
    InMemoryComplaintRepository,
    MutableClock,
]:
    resolved_clock = clock or MutableClock()
    settings = Settings.for_testing(telegram_conversation_ttl_seconds=ttl_seconds)
    repo = InMemoryComplaintRepository()
    service = ComplaintService(
        repository=repo,
        audit_sink=InMemoryAuditSink(),
        clock=resolved_clock,
        settings=settings,
    )
    store = InMemoryConversationStore()
    handler = TelegramUpdateHandler(
        complaint_service=service,
        conversation_store=store,
        clock=resolved_clock,
        settings=settings,
    )
    return handler, store, repo, resolved_clock


def _cmd(user: str, command: str, args: str = "") -> IncomingTelegramEvent:
    return IncomingTelegramEvent(
        user_key=user,
        chat_id=user,
        event_type=IncomingTelegramEventType.COMMAND,
        command=command,
        command_args=args,
    )


def _cb(user: str, data: str) -> IncomingTelegramEvent:
    return IncomingTelegramEvent(
        user_key=user,
        chat_id=user,
        event_type=IncomingTelegramEventType.CALLBACK,
        callback_data=data,
    )


def _txt(user: str, text: str) -> IncomingTelegramEvent:
    return IncomingTelegramEvent(
        user_key=user,
        chat_id=user,
        event_type=IncomingTelegramEventType.TEXT,
        text=text,
    )


async def test_start_initializes_language_selection_and_portal_intro() -> None:
    handler, store, _, _ = _make_handler()
    actions = await handler.handle_event(_cmd("1001", "start"))

    assert len(actions) == 1
    assert "Welcome to TakrarSetu, the Nanded district grievance portal." in actions[0].text
    assert actions[0].keyboard is not None
    buttons = [btn.callback_data for row in actions[0].keyboard for btn in row]
    assert buttons == ["lang:en", "lang:hi", "lang:mr"]

    session = await store.get("1001")
    assert session is not None
    assert session.state == ConversationState.LANGUAGE_SELECTION


@pytest.mark.parametrize(
    ("lang", "expected_snippet"),
    [
        (Language.EN, "describe your grievance"),
        (Language.HI, "शिकायत का विवरण"),
        (Language.MR, "तक्रार मजकूर संदेशात"),
    ],
)
async def test_language_selection_drives_subsequent_prompts(
    lang: Language,
    expected_snippet: str,
) -> None:
    handler, store, _, _ = _make_handler()
    await handler.handle_event(_cmd("1002", "start"))
    actions = await handler.handle_event(_cb("1002", f"lang:{lang.value}"))

    assert expected_snippet in actions[0].text
    session = await store.get("1002")
    assert session is not None
    assert session.language == lang
    assert session.state == ConversationState.DESCRIPTION


async def test_description_validation_rejects_empty_short_long_and_unsupported() -> None:
    handler, store, _, _ = _make_handler()
    await handler.handle_event(_cmd("1003", "start"))
    await handler.handle_event(_cb("1003", "lang:en"))

    # Empty whitespace
    empty_res = await handler.handle_event(_txt("1003", "   "))
    assert "10 and 2000 characters" in empty_res[0].text

    # Too short
    short_res = await handler.handle_event(_txt("1003", "Broken"))
    assert "10 and 2000 characters" in short_res[0].text

    # Excessively long
    long_res = await handler.handle_event(_txt("1003", "x" * 2005))
    assert "10 and 2000 characters" in long_res[0].text

    # Unsupported media message
    media_res = await handler.handle_event(
        IncomingTelegramEvent(
            user_key="1003",
            chat_id="1003",
            event_type=IncomingTelegramEventType.UNSUPPORTED,
        )
    )
    assert "Only text messages are supported" in media_res[0].text

    session = await store.get("1003")
    assert session is not None
    assert session.state == ConversationState.DESCRIPTION


async def test_category_location_urgency_and_review_before_confirmation() -> None:
    handler, store, repo, _ = _make_handler()
    await handler.handle_event(_cmd("1004", "start"))
    await handler.handle_event(_cb("1004", "lang:en"))
    cat_prompt = await handler.handle_event(
        _txt("1004", "Water cooler on second floor is leaking continuously.")
    )
    assert cat_prompt[0].keyboard is not None

    # Invalid category input keeps state in CATEGORY
    bad_cat = await handler.handle_event(_cb("1004", "cat:nonexistent"))
    assert "not valid" in bad_cat[0].text
    session = await store.get("1004")
    assert session is not None and session.state == ConversationState.CATEGORY

    loc_prompt = await handler.handle_event(_cb("1004", "cat:facilities_maintenance"))
    assert "near the bus stand, Shivaji Nagar, Nanded taluka" in loc_prompt[0].text

    # Invalid location rejected
    bad_loc = await handler.handle_event(_txt("1004", "A"))
    assert "valid location" in bad_loc[0].text

    urg_prompt = await handler.handle_event(_txt("1004", "Building A, Floor 2"))
    assert urg_prompt[0].keyboard is not None
    urg_buttons = [btn.callback_data for row in urg_prompt[0].keyboard for btn in row]
    assert urg_buttons == ["urg:low", "urg:normal", "urg:high", "urg:urgent"]

    review = await handler.handle_event(_cb("1004", "urg:normal"))
    assert "Language:" in review[0].text
    assert "Category:" in review[0].text
    assert "Location:" in review[0].text
    assert "Urgency:" in review[0].text
    assert "Description:" in review[0].text

    # No complaint created before explicit confirmation!
    created = await repo.list_by_channel_user(
        originating_channel=Channel.TELEGRAM,
        channel_user_ref="1004",
    )
    assert created == ()


async def test_editing_preserves_other_fields_and_returns_to_confirmation() -> None:
    handler, store, repo, _ = _make_handler()
    await handler.handle_event(_cmd("1005", "start"))
    await handler.handle_event(_cb("1005", "lang:en"))
    await handler.handle_event(_txt("1005", "Projector in lecture hall is flickering badly."))
    await handler.handle_event(_cb("1005", "cat:academic_support"))
    await handler.handle_event(_txt("1005", "Block B"))
    await handler.handle_event(_cb("1005", "urg:low"))

    edit_menu = await handler.handle_event(_cb("1005", "action:edit"))
    assert "Which field" in edit_menu[0].text

    prompt_loc = await handler.handle_event(_cb("1005", "edit:location"))
    assert "Shivaji Nagar, Nanded taluka" in prompt_loc[0].text
    updated_review = await handler.handle_event(_txt("1005", "Library Seminar Room 3"))

    assert "Library Seminar Room 3" in updated_review[0].text
    assert "Projector in lecture hall is flickering badly." in updated_review[0].text
    session = await store.get("1005")
    assert session is not None and session.state == ConversationState.CONFIRMATION
    assert (
        await repo.list_by_channel_user(
            originating_channel=Channel.TELEGRAM,
            channel_user_ref="1005",
        )
        == ()
    )

    confirm_res = await handler.handle_event(_cb("1005", "action:confirm"))
    assert "HF-" in confirm_res[0].text
    assert "awaiting department review" in confirm_res[0].text.lower()


async def test_repeated_confirm_taps_do_not_create_duplicate_complaints() -> None:
    handler, _, repo, _ = _make_handler()
    await handler.handle_event(_cmd("1006", "start"))
    await handler.handle_event(_cb("1006", "lang:en"))
    await handler.handle_event(_txt("1006", "Hostel corridor lights are out since yesterday."))
    await handler.handle_event(_cb("1006", "cat:hostel_dining"))
    await handler.handle_event(_txt("1006", "Hostel Wing C"))
    await handler.handle_event(_cb("1006", "urg:high"))

    first = await handler.handle_event(_cb("1006", "action:confirm"))
    second = await handler.handle_event(_cb("1006", "action:confirm"))

    records = await repo.list_by_channel_user(
        originating_channel=Channel.TELEGRAM,
        channel_user_ref="1006",
    )
    assert len(records) == 1
    assert records[0].complaint_id in first[0].text
    assert records[0].complaint_id in second[0].text
    assert "No duplicate complaint was created" in second[0].text


async def test_cancel_command_and_button_clear_draft_without_creating_complaint() -> None:
    handler, store, repo, _ = _make_handler()
    await handler.handle_event(_cmd("1007", "start"))
    await handler.handle_event(_cb("1007", "lang:hi"))
    await handler.handle_event(_txt("1007", "प्रयोगशाला में कंप्यूटर काम नहीं कर रहे हैं।"))

    res = await handler.handle_event(_cmd("1007", "cancel"))
    assert "रद्द" in res[0].text

    session = await store.get("1007")
    assert session is not None
    assert session.state == ConversationState.CANCELLED
    assert session.description is None
    assert (
        await repo.list_by_channel_user(
            originating_channel=Channel.TELEGRAM,
            channel_user_ref="1007",
        )
        == ()
    )

    # Cancel from confirmation button
    await handler.handle_event(_cmd("1008", "start"))
    await handler.handle_event(_cb("1008", "lang:en"))
    await handler.handle_event(_txt("1008", "Broken bench in reading room."))
    await handler.handle_event(_cb("1008", "cat:facilities_maintenance"))
    await handler.handle_event(_txt("1008", "Library"))
    await handler.handle_event(_cb("1008", "urg:low"))
    btn_cancel = await handler.handle_event(_cb("1008", "action:cancel"))
    assert "Submission cancelled" in btn_cancel[0].text
    assert (
        await repo.list_by_channel_user(
            originating_channel=Channel.TELEGRAM,
            channel_user_ref="1008",
        )
        == ()
    )


async def test_help_preserves_active_draft_state() -> None:
    handler, store, _, _ = _make_handler()
    await handler.handle_event(_cmd("1009", "start"))
    await handler.handle_event(_cb("1009", "lang:en"))
    help_res = await handler.handle_event(_cmd("1009", "help"))
    assert "/status" in help_res[0].text

    session = await store.get("1009")
    assert session is not None
    assert session.state == ConversationState.DESCRIPTION


async def test_invalid_transitions_rejected_and_expired_sessions_cleared() -> None:
    with pytest.raises(ValidationAppError, match="Invalid conversation transition"):
        assert_valid_transition(ConversationState.IDLE, ConversationState.COMPLETED)

    handler, store, _, clock = _make_handler(ttl_seconds=300)
    # Message before /start stays IDLE
    idle_res = await handler.handle_event(_txt("1010", "hello"))
    assert "/start" in idle_res[0].text

    # Start and advance past TTL
    await handler.handle_event(_cmd("1010", "start"))
    await handler.handle_event(_cb("1010", "lang:en"))
    await handler.handle_event(_txt("1010", "Lab safety equipment needs replacement soon."))

    clock.advance(400)
    expired_res = await handler.handle_event(_cb("1010", "cat:facilities_maintenance"))
    assert "expired" in expired_res[0].text.lower()

    session = await store.get("1010")
    assert session is not None
    assert session.state == ConversationState.IDLE
    assert session.description is None
