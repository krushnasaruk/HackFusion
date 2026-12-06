"""python-telegram-bot adapter isolating Telegram SDK types and network transport.

Importing this module performs zero network calls, requires no bot token, and
does not start polling.
"""

from __future__ import annotations

import logging
from collections.abc import Mapping
from typing import Any, Protocol

from pydantic import SecretStr
from telegram import Bot, InlineKeyboardButton, InlineKeyboardMarkup, Update
from telegram.error import TelegramError
from telegram.ext import Application, ApplicationBuilder

from app.channels.telegram.handlers import (
    IncomingTelegramEvent,
    IncomingTelegramEventType,
    OutgoingTelegramAction,
    TelegramUpdateHandler,
)
from app.channels.telegram.keyboards import KeyboardMarkupSpec
from app.core.errors import ValidationAppError
from app.core.logging import APP_LOGGER_NAME
from app.core.security import mask_identifier

_adapter_logger = logging.getLogger(f"{APP_LOGGER_NAME}.telegram.adapter")


class TelegramReplySender(Protocol):
    """Protocol abstracting Telegram outbound message delivery for testability."""

    async def send_actions(
        self,
        actions: tuple[OutgoingTelegramAction, ...],
        *,
        callback_query_id: str | None = None,
    ) -> None:
        """Deliver outgoing Telegram actions to the Telegram Bot API."""
        ...


def to_telegram_markup(spec: KeyboardMarkupSpec | None) -> InlineKeyboardMarkup | None:
    """Convert library-neutral keyboard specs to python-telegram-bot InlineKeyboardMarkup."""
    if spec is None:
        return None
    rows = [
        [InlineKeyboardButton(text=btn.text, callback_data=btn.callback_data) for btn in row]
        for row in spec
    ]
    return InlineKeyboardMarkup(rows)


def normalize_ptb_update(update: Update) -> IncomingTelegramEvent | None:
    """Normalize a python-telegram-bot Update into an internal event.

    Note: Personal profile metadata (username, first_name, last_name) is
    intentionally omitted to avoid retaining unnecessary personal data.
    """
    user = update.effective_user
    chat = update.effective_chat
    if user is None or chat is None:
        return None

    user_key = str(user.id)
    chat_id = str(chat.id)

    if update.callback_query is not None:
        return IncomingTelegramEvent(
            user_key=user_key,
            chat_id=chat_id,
            event_type=IncomingTelegramEventType.CALLBACK,
            callback_data=update.callback_query.data,
        )

    message = update.effective_message
    if message is None:
        return None

    text = message.text
    if isinstance(text, str):
        stripped = text.strip()
        if stripped.startswith("/"):
            parts = stripped.split(maxsplit=1)
            raw_command = parts[0].lstrip("/").split("@", 1)[0].lower()
            args = parts[1].strip() if len(parts) > 1 else ""
            return IncomingTelegramEvent(
                user_key=user_key,
                chat_id=chat_id,
                event_type=IncomingTelegramEventType.COMMAND,
                command=raw_command,
                command_args=args,
                text=stripped,
            )
        return IncomingTelegramEvent(
            user_key=user_key,
            chat_id=chat_id,
            event_type=IncomingTelegramEventType.TEXT,
            text=text,
        )

    return IncomingTelegramEvent(
        user_key=user_key,
        chat_id=chat_id,
        event_type=IncomingTelegramEventType.UNSUPPORTED,
    )


class PTBBotReplySender:
    """Live Telegram Bot API sender supporting webhook Bot or polling Application."""

    def __init__(
        self,
        bot_or_app: Application[Any, Any, Any, Any, Any, Any] | Bot | None = None,
        *,
        bot_token: SecretStr | None = None,
    ) -> None:
        self._bot_or_app = bot_or_app
        self._bot_token = bot_token
        self._lazy_bot: Bot | None = None

    def _resolve_bot(self) -> Bot | None:
        if self._bot_or_app is not None:
            bot_attr = getattr(self._bot_or_app, "bot", self._bot_or_app)
            return bot_attr  # type: ignore[return-value]
        if self._lazy_bot is None and self._bot_token is not None:
            raw = self._bot_token.get_secret_value().strip()
            if raw:
                self._lazy_bot = Bot(token=raw)
        return self._lazy_bot

    async def send_actions(
        self,
        actions: tuple[OutgoingTelegramAction, ...],
        *,
        callback_query_id: str | None = None,
    ) -> None:
        bot = self._resolve_bot()
        if bot is None:
            return
        answered = False
        for action in actions:
            if callback_query_id is not None and not answered:
                answered = True
                try:
                    await bot.answer_callback_query(
                        callback_query_id=callback_query_id,
                        text=action.callback_answer_text,
                    )
                except (TelegramError, ValueError, OSError) as exc:
                    _adapter_logger.warning(
                        "Telegram callback acknowledgement failed safely",
                        extra={
                            "context": {
                                "chat_id_masked": mask_identifier(str(action.chat_id)),
                                "error_type": type(exc).__name__,
                            }
                        },
                    )
            try:
                await bot.send_message(
                    chat_id=int(action.chat_id),
                    text=action.text,
                    parse_mode=action.parse_mode,
                    reply_markup=to_telegram_markup(action.keyboard),
                )
            except (TelegramError, ValueError, OSError) as exc:
                _adapter_logger.warning(
                    "Telegram outbound action delivery failed safely",
                    extra={
                        "context": {
                            "chat_id_masked": mask_identifier(str(action.chat_id)),
                            "error_type": type(exc).__name__,
                        }
                    },
                )


class TelegramBotAdapter:
    """Replaceable adapter isolating python-telegram-bot behind hackfusion contracts."""

    def __init__(
        self,
        *,
        handler: TelegramUpdateHandler,
        bot_token: SecretStr | None = None,
        reply_sender: TelegramReplySender | None = None,
    ) -> None:
        self._handler = handler
        self._bot_token = bot_token
        self._reply_sender = reply_sender

    def require_bot_token(self) -> str:
        """Validate bot token availability without logging or echoing secrets."""
        if self._bot_token is None or not self._bot_token.get_secret_value().strip():
            raise ValidationAppError(
                "TELEGRAM_BOT_TOKEN is missing. Configure TELEGRAM_BOT_TOKEN in .env "
                "before starting the Telegram bot.",
                code="telegram_token_missing",
            )
        return self._bot_token.get_secret_value().strip()

    async def process_update(
        self,
        update: Update,
        *,
        request_id: str | None = None,
        deliver_replies: bool = True,
    ) -> tuple[OutgoingTelegramAction, ...]:
        """Normalize and process a Telegram Update, optionally delivering replies."""
        event = normalize_ptb_update(update)
        if event is None:
            return ()
        actions = await self._handler.handle_event(event, request_id=request_id)
        if deliver_replies and self._reply_sender is not None:
            cb_id = update.callback_query.id if update.callback_query else None
            await self._reply_sender.send_actions(actions, callback_query_id=cb_id)
        return actions

    async def process_raw_payload(
        self,
        payload: Mapping[str, Any],
        *,
        request_id: str | None = None,
        deliver_replies: bool = False,
    ) -> tuple[OutgoingTelegramAction, ...]:
        """Parse raw Telegram webhook JSON via Update.de_json and process it."""
        try:
            update = Update.de_json(dict(payload), bot=None)
        except (KeyError, TypeError, ValueError) as exc:
            raise ValidationAppError(
                "Invalid Telegram update payload.",
                code="invalid_telegram_update",
            ) from exc
        if update is None:
            raise ValidationAppError(
                "Invalid Telegram update payload.",
                code="invalid_telegram_update",
            )
        return await self.process_update(
            update,
            request_id=request_id,
            deliver_replies=deliver_replies,
        )

    def build_ptb_application(self) -> Application[Any, Any, Any, Any, Any, Any]:
        """Build a python-telegram-bot Application wired to this adapter's handlers."""
        from app.channels.telegram.router import register_ptb_handlers

        token = self.require_bot_token()
        application = ApplicationBuilder().token(token).build()
        if self._reply_sender is None:
            self._reply_sender = PTBBotReplySender(application)
        register_ptb_handlers(application, self)
        return application

    def run_polling(self) -> None:
        """Start long polling (explicit developer CLI only; never auto-run in FastAPI)."""
        application = self.build_ptb_application()
        application.run_polling(drop_pending_updates=False)
