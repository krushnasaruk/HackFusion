"""python-telegram-bot adapter isolating Telegram SDK types and network transport.

Importing this module performs zero network calls, requires no bot token, and
does not start polling.
"""

from __future__ import annotations

import html
import logging
from collections.abc import Awaitable, Callable, Mapping
from typing import Any, Protocol

from pydantic import SecretStr
from telegram import Bot, InlineKeyboardButton, InlineKeyboardMarkup, Update
from telegram.error import TelegramError
from telegram.ext import Application, ApplicationBuilder

from app.ai.stt import SpeechToTextProvider, validate_audio_upload
from app.channels.telegram.handlers import (
    IncomingTelegramEvent,
    IncomingTelegramEventType,
    OutgoingTelegramAction,
    TelegramUpdateHandler,
)
from app.channels.telegram.keyboards import KeyboardMarkupSpec
from app.core.config import Settings
from app.core.errors import ServiceUnavailableError, ValidationAppError
from app.core.logging import APP_LOGGER_NAME
from app.core.security import mask_identifier

TelegramAudioDownloader = Callable[[str], Awaitable[bytes]]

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

    voice = getattr(message, "voice", None)
    if voice is not None and getattr(voice, "file_id", None):
        return IncomingTelegramEvent(
            user_key=user_key,
            chat_id=chat_id,
            event_type=IncomingTelegramEventType.VOICE,
            audio_file_id=str(voice.file_id),
            audio_mime_type=getattr(voice, "mime_type", None) or "audio/ogg",
            audio_file_name="voice.ogg",
            audio_file_size=getattr(voice, "file_size", None),
            audio_duration_seconds=getattr(voice, "duration", None),
        )

    audio = getattr(message, "audio", None)
    if audio is not None and getattr(audio, "file_id", None):
        return IncomingTelegramEvent(
            user_key=user_key,
            chat_id=chat_id,
            event_type=IncomingTelegramEventType.VOICE,
            audio_file_id=str(audio.file_id),
            audio_mime_type=getattr(audio, "mime_type", None) or "audio/mpeg",
            audio_file_name=getattr(audio, "file_name", None) or "audio.mp3",
            audio_file_size=getattr(audio, "file_size", None),
            audio_duration_seconds=getattr(audio, "duration", None),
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
        stt_provider: SpeechToTextProvider | None = None,
        settings: Settings | None = None,
        audio_downloader: TelegramAudioDownloader | None = None,
    ) -> None:
        self._handler = handler
        self._bot_token = bot_token
        self._reply_sender = reply_sender
        self._stt_provider = stt_provider
        self._settings = settings
        self._audio_downloader = audio_downloader

    async def _download_audio(self, file_id: str) -> bytes:
        if self._audio_downloader is not None:
            return await self._audio_downloader(file_id)
        if self._bot_token is None or not self._bot_token.get_secret_value().strip():
            raise ServiceUnavailableError(
                "Telegram bot token is unavailable to download voice audio.",
                code="telegram_audio_unavailable",
            )
        bot = Bot(token=self._bot_token.get_secret_value().strip())
        tg_file = await bot.get_file(file_id)
        raw = await tg_file.download_as_bytearray()
        return bytes(raw)

    async def _transcribe_voice_event(
        self,
        event: IncomingTelegramEvent,
    ) -> tuple[IncomingTelegramEvent, str | None]:
        if self._stt_provider is None or not event.audio_file_id:
            return event, None
        max_bytes = (
            self._settings.stt_max_file_bytes if self._settings is not None else 10 * 1024 * 1024
        )
        max_duration = (
            self._settings.stt_max_duration_seconds if self._settings is not None else 180
        )
        if event.audio_file_size is not None and event.audio_file_size > max_bytes:
            raise ValidationAppError(
                "Voice message exceeds maximum allowed file size.",
                code="audio_too_large",
            )
        if event.audio_duration_seconds is not None and event.audio_duration_seconds > max_duration:
            raise ValidationAppError(
                f"Voice message exceeds maximum allowed {max_duration} seconds.",
                code="audio_too_long",
            )
        audio_bytes = await self._download_audio(event.audio_file_id)
        safe_name, safe_mime = validate_audio_upload(
            filename=event.audio_file_name,
            content_type=event.audio_mime_type,
            payload=audio_bytes,
            duration_seconds=event.audio_duration_seconds,
            max_bytes=max_bytes,
            max_duration_seconds=max_duration,
        )
        stt_res = await self._stt_provider.transcribe(
            audio_bytes=audio_bytes,
            filename=safe_name,
            content_type=safe_mime,
            duration_seconds=event.audio_duration_seconds,
        )
        label = "Voice Transcript (mock)" if stt_res.is_mock else "Voice Transcript"
        banner = f"<b>{label}:</b> {html.escape(stt_res.transcript)}"
        converted = IncomingTelegramEvent(
            user_key=event.user_key,
            chat_id=event.chat_id,
            event_type=IncomingTelegramEventType.TEXT,
            text=stt_res.transcript,
            voice_transcribed=True,
            voice_is_mock=stt_res.is_mock,
        )
        return converted, banner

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
        voice_banner: str | None = None
        if event.event_type == IncomingTelegramEventType.VOICE and self._stt_provider is not None:
            try:
                event, voice_banner = await self._transcribe_voice_event(event)
            except (ValidationAppError, ServiceUnavailableError, TelegramError, OSError) as exc:
                _adapter_logger.warning(
                    "Telegram voice transcription failed safely",
                    extra={"context": {"error_type": type(exc).__name__}},
                )
                err_actions: tuple[OutgoingTelegramAction, ...] = (
                    OutgoingTelegramAction(
                        chat_id=event.chat_id,
                        text=(
                            "Sorry, I could not transcribe that voice message. "
                            "Please send a shorter audio clip or type your complaint."
                        ),
                    ),
                )
                if deliver_replies and self._reply_sender is not None:
                    await self._reply_sender.send_actions(err_actions, callback_query_id=None)
                return err_actions
        actions = await self._handler.handle_event(event, request_id=request_id)
        if voice_banner and actions:
            first = actions[0]
            actions = (
                first.model_copy(update={"text": f"{voice_banner}\n\n{first.text}"}),
                *actions[1:],
            )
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
