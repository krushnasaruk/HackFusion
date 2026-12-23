"""Library-independent Telegram conversation update handler."""

from __future__ import annotations

import hashlib
import logging
from dataclasses import dataclass
from datetime import datetime
from enum import StrEnum
from typing import Literal
from uuid import uuid4

from pydantic import BaseModel, ConfigDict

from app.ai.models import AIExecutionStatus, AITriageResult
from app.ai.services.ai_triage_service import AITriageService
from app.channels.intake_service import UnifiedChannelIntakeService
from app.channels.telegram.conversation import (
    ACTIVE_DRAFT_STATES,
    ConversationSession,
    ConversationState,
    ConversationStore,
    assert_valid_transition,
)
from app.channels.telegram.keyboards import (
    KeyboardMarkupSpec,
    category_keyboard,
    confirmation_keyboard,
    edit_menu_keyboard,
    language_keyboard,
    urgency_keyboard,
)
from app.channels.telegram.messages import (
    ai_clarification_prompt,
    ai_fallback_manual_notice,
    already_completed_message,
    cancelled_message,
    category_prompt,
    completion_message,
    description_prompt,
    edit_field_prompt,
    expired_session_prompt,
    format_single_status,
    format_status_list,
    help_message,
    idle_prompt,
    invalid_complaint_id_message,
    invalid_step_input_prompt,
    language_select_prompt,
    language_updated_message,
    location_prompt,
    no_active_draft_message,
    review_card_message,
    safe_internal_error_message,
    status_denied_or_not_found_message,
    status_empty_message,
    triage_welcome_prompt,
    unsupported_message_type_prompt,
    urgency_prompt,
    validation_feedback,
    welcome_language_prompt,
)
from app.core.config import Settings
from app.core.errors import (
    AuthorizationError,
    NotFoundError,
    ServiceUnavailableError,
    ValidationAppError,
)
from app.core.logging import APP_LOGGER_NAME
from app.core.security import mask_identifier
from app.interfaces.clock import Clock
from app.models.enums import Channel, Language, UrgencyLevel
from app.models.ids import is_valid_complaint_id
from app.services.complaint_service import ComplaintService

_telegram_logger = logging.getLogger(f"{APP_LOGGER_NAME}.telegram")


class IncomingTelegramEventType(StrEnum):
    """Normalized incoming Telegram event types."""

    COMMAND = "command"
    TEXT = "text"
    VOICE = "voice"
    CALLBACK = "callback"
    UNSUPPORTED = "unsupported"


class IncomingTelegramEvent(BaseModel):
    """Minimal normalized Telegram event discarding unnecessary personal fields."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    user_key: str
    chat_id: str
    event_type: IncomingTelegramEventType
    command: str | None = None
    command_args: str = ""
    text: str | None = None
    callback_data: str | None = None
    audio_file_id: str | None = None
    audio_mime_type: str | None = None
    audio_file_name: str | None = None
    audio_file_size: int | None = None
    audio_duration_seconds: int | None = None
    voice_transcribed: bool = False
    voice_is_mock: bool = False


class OutgoingTelegramAction(BaseModel):
    """Library-neutral outgoing Telegram response action."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    chat_id: str
    text: str
    parse_mode: Literal["HTML"] | None = "HTML"
    keyboard: KeyboardMarkupSpec | None = None
    callback_answer_text: str | None = None


@dataclass(frozen=True, slots=True)
class _PendingTelegramAITriage:
    session_snapshot: ConversationSession
    raw_message: str
    known_location: str | None
    known_duration: str | None
    asked_fields: tuple[str, ...]
    request_id: str | None
    original_message: str


class TelegramUpdateHandler:
    """Orchestrate Telegram conversational intake using reusable backend services."""

    def __init__(
        self,
        *,
        complaint_service: ComplaintService,
        conversation_store: ConversationStore,
        clock: Clock,
        settings: Settings,
        ai_triage_service: AITriageService | None = None,
        intake_service: UnifiedChannelIntakeService | None = None,
    ) -> None:
        self._complaint_service = complaint_service
        self._store = conversation_store
        self._clock = clock
        self._settings = settings
        self._ai_triage_service = ai_triage_service
        self._intake_service = intake_service or UnifiedChannelIntakeService(
            complaint_service=complaint_service,
            clock=clock,
            settings=settings,
            ai_triage_service=ai_triage_service,
        )

    async def handle_event(
        self,
        event: IncomingTelegramEvent,
        *,
        request_id: str | None = None,
    ) -> tuple[OutgoingTelegramAction, ...]:
        """Process a single normalized Telegram event under a per-user lock."""
        masked_user = mask_identifier(event.user_key)
        try:
            async with self._store.user_lock(event.user_key):
                outcome = await self._process_event(event, request_id=request_id)
            if isinstance(outcome, _PendingTelegramAITriage):
                ai_result = await self._intake_service.run_channel_ai_triage(
                    channel=Channel.TELEGRAM,
                    user_key=event.user_key,
                    message=outcome.raw_message,
                    language_hint=outcome.session_snapshot.language,
                    known_location=outcome.known_location,
                    known_duration=outcome.known_duration,
                    clarification_count=outcome.session_snapshot.clarification_count,
                    asked_fields=outcome.asked_fields,
                    ai_triage_override=self._ai_triage_service,
                    request_id=outcome.request_id,
                )
                async with self._store.user_lock(event.user_key):
                    latest = await self._store.get(event.user_key)
                    if (
                        latest is None
                        or latest.submission_idempotency_key
                        != outcome.session_snapshot.submission_idempotency_key
                        or latest.state
                        not in {ConversationState.DESCRIPTION, ConversationState.CLARIFICATION}
                    ):
                        fallback_lang = (
                            latest.language
                            if latest is not None and latest.language is not None
                            else Language.EN
                        )
                        return (
                            OutgoingTelegramAction(
                                chat_id=event.chat_id,
                                text=idle_prompt(fallback_lang),
                            ),
                        )
                    return (
                        await self._finalize_ai_triage_flow(
                            event,
                            session=latest,
                            result=ai_result,
                            raw_message=outcome.raw_message,
                            known_location=outcome.known_location,
                            known_duration=outcome.known_duration,
                            original_message=outcome.original_message,
                        ),
                    )
            return outcome
        except ServiceUnavailableError:
            _telegram_logger.error(
                "Backend persistence unavailable while handling Telegram update",
                extra={
                    "context": {
                        "user_ref_masked": masked_user,
                        "event_type": event.event_type.value,
                        "command": event.command or "",
                    }
                },
            )
            return (
                OutgoingTelegramAction(
                    chat_id=event.chat_id,
                    text=safe_internal_error_message(Language.EN),
                    callback_answer_text=(
                        "Service unavailable"
                        if event.event_type == IncomingTelegramEventType.CALLBACK
                        else None
                    ),
                ),
            )
        except Exception:
            _telegram_logger.exception(
                "Unhandled error while processing Telegram update",
                extra={
                    "context": {
                        "user_ref_masked": masked_user,
                        "event_type": event.event_type.value,
                        "command": event.command or "",
                    }
                },
            )
            lang = Language.EN
            try:
                session = await self._store.get(event.user_key)
                if session and session.language:
                    lang = session.language
            except Exception:
                lang = Language.EN
            return (
                OutgoingTelegramAction(
                    chat_id=event.chat_id,
                    text=safe_internal_error_message(lang),
                    callback_answer_text=(
                        "Error" if event.event_type == IncomingTelegramEventType.CALLBACK else None
                    ),
                ),
            )

    async def _process_event(
        self,
        event: IncomingTelegramEvent,
        *,
        request_id: str | None,
    ) -> tuple[OutgoingTelegramAction, ...] | _PendingTelegramAITriage:
        now = self._clock.now_utc()
        session = await self._store.get(event.user_key)
        lang = session.language if session and session.language else Language.EN
        command = event.command.lower() if event.command else None

        if (
            session is not None
            and session.is_expired(now, self._settings.telegram_conversation_ttl_seconds)
            and command not in {"start", "triage"}
        ):
            cleared = session.clear_draft(now=now, next_state=ConversationState.IDLE)
            await self._store.save(cleared)
            session = cleared
            _telegram_logger.info(
                "Expired inactive Telegram draft",
                extra={"context": {"user_ref_masked": mask_identifier(event.user_key)}},
            )
            if command not in {"help", "status"}:
                return (
                    OutgoingTelegramAction(
                        chat_id=event.chat_id,
                        text=expired_session_prompt(lang),
                        callback_answer_text=(
                            "Session expired"
                            if event.event_type == IncomingTelegramEventType.CALLBACK
                            else None
                        ),
                    ),
                )

        if event.event_type == IncomingTelegramEventType.COMMAND:
            return await self._handle_command(
                event,
                session=session,
                command=command,
                now=now,
                request_id=request_id,
            )

        if session is None or session.state in {
            ConversationState.IDLE,
            ConversationState.COMPLETED,
            ConversationState.CANCELLED,
        }:
            if event.voice_transcribed and event.text:
                fresh_voice = ConversationSession(
                    user_key=event.user_key,
                    state=ConversationState.DESCRIPTION,
                    language=lang,
                    intake_mode="ai" if self._ai_triage_service is not None else "manual",
                    submission_idempotency_key=uuid4().hex,
                    created_at=now,
                    updated_at=now,
                )
                await self._store.save(fresh_voice)
                return await self._handle_active_step(
                    event,
                    session=fresh_voice,
                    lang=lang,
                    request_id=request_id,
                )
            return await self._handle_inactive_state(event, session=session, lang=lang)

        if event.event_type in {
            IncomingTelegramEventType.UNSUPPORTED,
            IncomingTelegramEventType.VOICE,
        }:
            return (await self._handle_unsupported(event, session=session, lang=lang),)

        return await self._handle_active_step(
            event,
            session=session,
            lang=lang,
            request_id=request_id,
        )

    async def _handle_command(
        self,
        event: IncomingTelegramEvent,
        *,
        session: ConversationSession | None,
        command: str | None,
        now: datetime,
        request_id: str | None = None,
    ) -> tuple[OutgoingTelegramAction, ...] | _PendingTelegramAITriage:
        lang = session.language if session and session.language else Language.EN

        if command == "start":
            fresh = ConversationSession(
                user_key=event.user_key,
                state=ConversationState.LANGUAGE_SELECTION,
                intake_mode="manual",
                submission_idempotency_key=uuid4().hex,
                created_at=now,
                updated_at=now,
            )
            await self._store.save(fresh)
            _telegram_logger.info(
                "Started Telegram grievance session",
                extra={"context": {"user_ref_masked": mask_identifier(event.user_key)}},
            )
            return (
                OutgoingTelegramAction(
                    chat_id=event.chat_id,
                    text=welcome_language_prompt(),
                    keyboard=language_keyboard(),
                ),
            )

        if command == "triage":
            fresh_ai = ConversationSession(
                user_key=event.user_key,
                state=ConversationState.DESCRIPTION,
                intake_mode="ai",
                language=lang,
                submission_idempotency_key=uuid4().hex,
                created_at=now,
                updated_at=now,
            )
            await self._store.save(fresh_ai)
            _telegram_logger.info(
                "Started AI-assisted Telegram grievance triage session",
                extra={"context": {"user_ref_masked": mask_identifier(event.user_key)}},
            )
            inline_text = event.command_args.strip()
            if inline_text:
                if len(inline_text) > self._settings.complaint_description_max_length:
                    return (
                        OutgoingTelegramAction(
                            chat_id=event.chat_id,
                            text=validation_feedback(
                                lang,
                                error_code="description_too_long",
                                min_length=self._settings.complaint_description_min_length,
                                max_length=self._settings.complaint_description_max_length,
                            ),
                        ),
                    )
                if self._ai_triage_service is None:
                    return (
                        await self._fallback_to_manual_category(
                            event,
                            session=fresh_ai,
                            lang=lang,
                            raw_message=inline_text,
                            original_message=fresh_ai.original_message or inline_text,
                            known_location=None,
                        ),
                    )
                return _PendingTelegramAITriage(
                    session_snapshot=fresh_ai,
                    raw_message=inline_text,
                    known_location=None,
                    known_duration=None,
                    asked_fields=(),
                    request_id=request_id,
                    original_message=fresh_ai.original_message or inline_text,
                )
            return (
                OutgoingTelegramAction(
                    chat_id=event.chat_id,
                    text=triage_welcome_prompt(lang),
                ),
            )

        if command == "help":
            return (
                OutgoingTelegramAction(
                    chat_id=event.chat_id,
                    text=help_message(lang),
                ),
            )

        if command == "cancel":
            if session is None or session.state not in ACTIVE_DRAFT_STATES:
                return (
                    OutgoingTelegramAction(
                        chat_id=event.chat_id,
                        text=no_active_draft_message(lang),
                    ),
                )
            assert_valid_transition(session.state, ConversationState.CANCELLED)
            cancelled = session.clear_draft(
                now=now,
                next_state=ConversationState.CANCELLED,
            )
            await self._store.save(cancelled)
            return (
                OutgoingTelegramAction(
                    chat_id=event.chat_id,
                    text=cancelled_message(lang),
                ),
            )

        if command == "status":
            return (
                await self._handle_status_command(
                    event=event,
                    lang=lang,
                    complaint_id_arg=event.command_args,
                ),
            )

        if command == "language":
            return (
                await self._handle_language_command(
                    event=event,
                    session=session,
                    lang=lang,
                    now=now,
                    lang_arg=event.command_args,
                ),
            )

        return (
            OutgoingTelegramAction(
                chat_id=event.chat_id,
                text=help_message(lang),
            ),
        )

    async def _handle_language_command(
        self,
        *,
        event: IncomingTelegramEvent,
        session: ConversationSession | None,
        lang: Language,
        now: datetime,
        lang_arg: str,
    ) -> OutgoingTelegramAction:
        arg = lang_arg.strip().lower()
        arg_map = {
            "en": Language.EN,
            "english": Language.EN,
            "hi": Language.HI,
            "hindi": Language.HI,
            "mr": Language.MR,
            "marathi": Language.MR,
        }
        chosen = arg_map.get(arg)
        if chosen is None:
            return OutgoingTelegramAction(
                chat_id=event.chat_id,
                text=language_select_prompt(lang),
                keyboard=language_keyboard(),
            )
        if session is None:
            updated = ConversationSession(
                user_key=event.user_key,
                state=ConversationState.IDLE,
                language=chosen,
                created_at=now,
                updated_at=now,
            )
            await self._store.save(updated)
            return OutgoingTelegramAction(
                chat_id=event.chat_id,
                text=language_updated_message(chosen),
            )
        return await self._apply_mid_flow_language(
            event=event,
            session=session,
            chosen=chosen,
            now=now,
        )

    async def _apply_mid_flow_language(
        self,
        *,
        event: IncomingTelegramEvent,
        session: ConversationSession,
        chosen: Language,
        now: datetime,
        callback_answer: str | None = None,
    ) -> OutgoingTelegramAction:
        refreshed_label = session.category_label
        if session.category_code is not None:
            cat = await self._complaint_service.resolve_category(session.category_code)
            if cat is not None:
                refreshed_label = cat.label_for(chosen)
        updated = session.model_copy(
            update={
                "language": chosen,
                "category_label": refreshed_label,
                "updated_at": now,
            }
        )
        await self._store.save(updated)
        if updated.state == ConversationState.CONFIRMATION and updated.is_ready_for_confirmation():
            return self._build_review_action(
                event.chat_id, updated, callback_answer=callback_answer
            )
        if (
            updated.state in ACTIVE_DRAFT_STATES
            and updated.state != ConversationState.LANGUAGE_SELECTION
        ):
            prompt_map = {
                ConversationState.DESCRIPTION: description_prompt(chosen),
                ConversationState.CATEGORY: category_prompt(chosen),
                ConversationState.LOCATION: location_prompt(chosen),
                ConversationState.URGENCY: urgency_prompt(chosen),
            }
            next_prompt = prompt_map.get(updated.state)
            kb = await self._keyboard_for_state(updated.state, chosen)
            text_out = (
                f"{language_updated_message(chosen)}\n\n{next_prompt}"
                if next_prompt
                else language_updated_message(chosen)
            )
            return OutgoingTelegramAction(
                chat_id=event.chat_id,
                text=text_out,
                keyboard=kb,
                callback_answer_text=callback_answer,
            )
        return OutgoingTelegramAction(
            chat_id=event.chat_id,
            text=language_updated_message(chosen),
            callback_answer_text=callback_answer,
        )

    async def _handle_status_command(
        self,
        *,
        event: IncomingTelegramEvent,
        lang: Language,
        complaint_id_arg: str,
    ) -> OutgoingTelegramAction:
        arg = complaint_id_arg.strip()
        if arg:
            candidate_id = arg.upper()
            if not is_valid_complaint_id(candidate_id):
                return OutgoingTelegramAction(
                    chat_id=event.chat_id,
                    text=invalid_complaint_id_message(lang),
                )
            try:
                record = await self._complaint_service.get_status_for_channel_user(
                    complaint_id=candidate_id,
                    originating_channel=Channel.TELEGRAM,
                    channel_user_ref=event.user_key,
                )
            except (NotFoundError, AuthorizationError):
                return OutgoingTelegramAction(
                    chat_id=event.chat_id,
                    text=status_denied_or_not_found_message(lang),
                )
            return OutgoingTelegramAction(
                chat_id=event.chat_id,
                text=format_single_status(lang, record),
            )

        records = await self._complaint_service.list_for_channel_user(
            originating_channel=Channel.TELEGRAM,
            channel_user_ref=event.user_key,
        )
        if not records:
            return OutgoingTelegramAction(
                chat_id=event.chat_id,
                text=status_empty_message(lang),
            )
        return OutgoingTelegramAction(
            chat_id=event.chat_id,
            text=format_status_list(lang, records),
        )

    async def _handle_inactive_state(
        self,
        event: IncomingTelegramEvent,
        *,
        session: ConversationSession | None,
        lang: Language,
    ) -> tuple[OutgoingTelegramAction, ...]:
        if (
            event.event_type == IncomingTelegramEventType.CALLBACK
            and event.callback_data
            and event.callback_data.startswith("lang:")
        ):
            code = event.callback_data.removeprefix("lang:")
            try:
                selected_lang = Language(code)
            except ValueError:
                return (
                    OutgoingTelegramAction(
                        chat_id=event.chat_id,
                        text=invalid_step_input_prompt(lang),
                        keyboard=language_keyboard(),
                        callback_answer_text="Unsupported language",
                    ),
                )
            now = self._clock.now_utc()
            updated = (
                session.model_copy(update={"language": selected_lang, "updated_at": now})
                if session is not None
                else ConversationSession(
                    user_key=event.user_key,
                    state=ConversationState.IDLE,
                    language=selected_lang,
                    created_at=now,
                    updated_at=now,
                )
            )
            await self._store.save(updated)
            return (
                OutgoingTelegramAction(
                    chat_id=event.chat_id,
                    text=language_updated_message(selected_lang),
                    callback_answer_text="Language updated",
                ),
            )
        if (
            session is not None
            and session.state == ConversationState.COMPLETED
            and event.event_type == IncomingTelegramEventType.CALLBACK
            and event.callback_data == "action:confirm"
            and session.completed_complaint_id is not None
        ):
            return (
                OutgoingTelegramAction(
                    chat_id=event.chat_id,
                    text=already_completed_message(lang, session.completed_complaint_id),
                    callback_answer_text="Already submitted",
                ),
            )
        return (
            OutgoingTelegramAction(
                chat_id=event.chat_id,
                text=idle_prompt(lang),
                callback_answer_text=(
                    "Use /start" if event.event_type == IncomingTelegramEventType.CALLBACK else None
                ),
            ),
        )

    async def _handle_unsupported(
        self,
        event: IncomingTelegramEvent,
        *,
        session: ConversationSession,
        lang: Language,
    ) -> OutgoingTelegramAction:
        if session.state in {
            ConversationState.DESCRIPTION,
            ConversationState.LOCATION,
            ConversationState.CLARIFICATION,
        }:
            return OutgoingTelegramAction(
                chat_id=event.chat_id,
                text=unsupported_message_type_prompt(lang),
            )
        return OutgoingTelegramAction(
            chat_id=event.chat_id,
            text=invalid_step_input_prompt(lang),
            keyboard=await self._keyboard_for_state(session.state, lang),
        )

    async def _handle_active_step(
        self,
        event: IncomingTelegramEvent,
        *,
        session: ConversationSession,
        lang: Language,
        request_id: str | None,
    ) -> tuple[OutgoingTelegramAction, ...] | _PendingTelegramAITriage:
        if (
            session.state != ConversationState.LANGUAGE_SELECTION
            and event.event_type == IncomingTelegramEventType.CALLBACK
            and event.callback_data
            and event.callback_data.startswith("lang:")
        ):
            code = event.callback_data.removeprefix("lang:")
            try:
                selected_lang = Language(code)
            except ValueError:
                return (
                    OutgoingTelegramAction(
                        chat_id=event.chat_id,
                        text=invalid_step_input_prompt(lang),
                        keyboard=language_keyboard(),
                        callback_answer_text="Unsupported language",
                    ),
                )
            return (
                await self._apply_mid_flow_language(
                    event=event,
                    session=session,
                    chosen=selected_lang,
                    now=self._clock.now_utc(),
                    callback_answer="Language updated",
                ),
            )
        if session.state == ConversationState.LANGUAGE_SELECTION:
            return (await self._step_language(event, session=session, lang=lang),)
        if session.state == ConversationState.DESCRIPTION:
            desc_res = await self._step_description(
                event,
                session=session,
                lang=lang,
                request_id=request_id,
            )
            return desc_res if isinstance(desc_res, _PendingTelegramAITriage) else (desc_res,)
        if session.state == ConversationState.CLARIFICATION:
            clar_res = await self._step_clarification(
                event,
                session=session,
                lang=lang,
                request_id=request_id,
            )
            return clar_res if isinstance(clar_res, _PendingTelegramAITriage) else (clar_res,)
        if session.state == ConversationState.CATEGORY:
            return (await self._step_category(event, session=session, lang=lang),)
        if session.state == ConversationState.LOCATION:
            return (await self._step_location(event, session=session, lang=lang),)
        if session.state == ConversationState.URGENCY:
            return (await self._step_urgency(event, session=session, lang=lang),)
        if session.state == ConversationState.CONFIRMATION:
            return (
                await self._step_confirmation(
                    event,
                    session=session,
                    lang=lang,
                    request_id=request_id,
                ),
            )
        return (
            OutgoingTelegramAction(
                chat_id=event.chat_id,
                text=idle_prompt(lang),
            ),
        )

    async def _step_language(
        self,
        event: IncomingTelegramEvent,
        *,
        session: ConversationSession,
        lang: Language,
    ) -> OutgoingTelegramAction:
        if event.event_type != IncomingTelegramEventType.CALLBACK or not (
            event.callback_data and event.callback_data.startswith("lang:")
        ):
            return OutgoingTelegramAction(
                chat_id=event.chat_id,
                text=invalid_step_input_prompt(lang),
                keyboard=language_keyboard(),
                callback_answer_text=(
                    "Invalid option"
                    if event.event_type == IncomingTelegramEventType.CALLBACK
                    else None
                ),
            )

        code = event.callback_data.removeprefix("lang:")
        try:
            selected_lang = Language(code)
        except ValueError:
            return OutgoingTelegramAction(
                chat_id=event.chat_id,
                text=invalid_step_input_prompt(lang),
                keyboard=language_keyboard(),
                callback_answer_text="Unsupported language",
            )

        now = self._clock.now_utc()
        if session.return_to_confirmation and session.is_ready_for_confirmation():
            assert_valid_transition(session.state, ConversationState.CONFIRMATION)
            refreshed_label = session.category_label
            if session.category_code is not None:
                cat = await self._complaint_service.resolve_category(session.category_code)
                if cat is not None:
                    refreshed_label = cat.label_for(selected_lang)
            updated = session.model_copy(
                update={
                    "state": ConversationState.CONFIRMATION,
                    "language": selected_lang,
                    "category_label": refreshed_label,
                    "return_to_confirmation": False,
                    "updated_at": now,
                }
            )
            await self._store.save(updated)
            return self._build_review_action(event.chat_id, updated, callback_answer="Updated")

        assert_valid_transition(session.state, ConversationState.DESCRIPTION)
        updated = session.model_copy(
            update={
                "state": ConversationState.DESCRIPTION,
                "language": selected_lang,
                "return_to_confirmation": False,
                "updated_at": now,
            }
        )
        await self._store.save(updated)
        return OutgoingTelegramAction(
            chat_id=event.chat_id,
            text=description_prompt(selected_lang),
            callback_answer_text="Language updated",
        )

    async def _step_description(
        self,
        event: IncomingTelegramEvent,
        *,
        session: ConversationSession,
        lang: Language,
        request_id: str | None = None,
    ) -> OutgoingTelegramAction | _PendingTelegramAITriage:
        if event.event_type == IncomingTelegramEventType.CALLBACK:
            return OutgoingTelegramAction(
                chat_id=event.chat_id,
                text=invalid_step_input_prompt(lang),
                callback_answer_text="Text required",
            )
        if event.event_type != IncomingTelegramEventType.TEXT:
            return OutgoingTelegramAction(
                chat_id=event.chat_id,
                text=unsupported_message_type_prompt(lang),
            )

        raw_text = (event.text or "").strip()
        if (
            session.intake_mode == "ai"
            and not session.return_to_confirmation
            and raw_text
            and len(raw_text) <= self._settings.complaint_description_max_length
        ):
            if self._ai_triage_service is not None:
                return _PendingTelegramAITriage(
                    session_snapshot=session,
                    raw_message=raw_text,
                    known_location=session.location,
                    known_duration=session.reported_duration,
                    asked_fields=(),
                    request_id=request_id,
                    original_message=session.original_message or raw_text,
                )
            return await self._fallback_to_manual_category(
                event,
                session=session,
                lang=lang,
                raw_message=raw_text,
            )

        try:
            cleaned = self._complaint_service.validate_description(event.text or "")
        except ValidationAppError as exc:
            return OutgoingTelegramAction(
                chat_id=event.chat_id,
                text=validation_feedback(
                    lang,
                    error_code=exc.code,
                    min_length=self._settings.complaint_description_min_length,
                    max_length=self._settings.complaint_description_max_length,
                ),
            )

        now = self._clock.now_utc()
        if session.return_to_confirmation and session.is_ready_for_confirmation():
            assert_valid_transition(session.state, ConversationState.CONFIRMATION)
            updated = session.model_copy(
                update={
                    "state": ConversationState.CONFIRMATION,
                    "description": cleaned,
                    "original_message": session.original_message or cleaned,
                    "return_to_confirmation": False,
                    "updated_at": now,
                }
            )
            await self._store.save(updated)
            return self._build_review_action(event.chat_id, updated)

        assert_valid_transition(session.state, ConversationState.CATEGORY)
        updated = session.model_copy(
            update={
                "state": ConversationState.CATEGORY,
                "description": cleaned,
                "return_to_confirmation": False,
                "updated_at": now,
            }
        )
        await self._store.save(updated)
        return OutgoingTelegramAction(
            chat_id=event.chat_id,
            text=category_prompt(lang),
            keyboard=category_keyboard(await self._complaint_service.list_categories(), lang),
        )

    async def _step_category(
        self,
        event: IncomingTelegramEvent,
        *,
        session: ConversationSession,
        lang: Language,
    ) -> OutgoingTelegramAction:
        categories = await self._complaint_service.list_categories()
        if event.event_type != IncomingTelegramEventType.CALLBACK or not (
            event.callback_data
            and (event.callback_data.startswith("cat:") or event.callback_data.startswith("cat_h:"))
        ):
            return OutgoingTelegramAction(
                chat_id=event.chat_id,
                text=invalid_step_input_prompt(lang),
                keyboard=category_keyboard(categories, lang),
                callback_answer_text=(
                    "Invalid option"
                    if event.event_type == IncomingTelegramEventType.CALLBACK
                    else None
                ),
            )

        category = None
        if event.callback_data.startswith("cat_h:"):
            target_digest = event.callback_data.removeprefix("cat_h:")
            for item in categories:
                if hashlib.sha256(item.code.encode("utf-8")).hexdigest()[:16] == target_digest:
                    category = item
                    break
        else:
            cat_code = event.callback_data.removeprefix("cat:")
            category = await self._complaint_service.resolve_category(cat_code)
        if category is None:
            return OutgoingTelegramAction(
                chat_id=event.chat_id,
                text=invalid_step_input_prompt(lang),
                keyboard=category_keyboard(categories, lang),
                callback_answer_text="Unknown category",
            )

        now = self._clock.now_utc()
        if (session.return_to_confirmation and session.is_ready_for_confirmation()) or (
            session.intake_mode == "ai"
            and session.language is not None
            and session.description is not None
            and session.location is not None
            and session.urgency is not None
        ):
            assert_valid_transition(session.state, ConversationState.CONFIRMATION)
            updated = session.model_copy(
                update={
                    "state": ConversationState.CONFIRMATION,
                    "category_code": category.code,
                    "category_label": category.label_for(lang),
                    "return_to_confirmation": False,
                    "updated_at": now,
                }
            )
            await self._store.save(updated)
            return self._build_review_action(event.chat_id, updated, callback_answer="Updated")

        assert_valid_transition(session.state, ConversationState.LOCATION)
        updated = session.model_copy(
            update={
                "state": ConversationState.LOCATION,
                "category_code": category.code,
                "category_label": category.label_for(lang),
                "return_to_confirmation": False,
                "updated_at": now,
            }
        )
        await self._store.save(updated)
        return OutgoingTelegramAction(
            chat_id=event.chat_id,
            text=location_prompt(lang),
            callback_answer_text="Category selected",
        )

    async def _step_location(
        self,
        event: IncomingTelegramEvent,
        *,
        session: ConversationSession,
        lang: Language,
    ) -> OutgoingTelegramAction:
        if event.event_type == IncomingTelegramEventType.CALLBACK:
            return OutgoingTelegramAction(
                chat_id=event.chat_id,
                text=invalid_step_input_prompt(lang),
                callback_answer_text="Text required",
            )
        if event.event_type != IncomingTelegramEventType.TEXT:
            return OutgoingTelegramAction(
                chat_id=event.chat_id,
                text=unsupported_message_type_prompt(lang),
            )

        try:
            cleaned = self._complaint_service.validate_location(event.text or "")
        except ValidationAppError as exc:
            return OutgoingTelegramAction(
                chat_id=event.chat_id,
                text=validation_feedback(
                    lang,
                    error_code=exc.code,
                    min_length=self._settings.complaint_location_min_length,
                    max_length=self._settings.complaint_location_max_length,
                ),
            )

        now = self._clock.now_utc()
        if (session.return_to_confirmation and session.is_ready_for_confirmation()) or (
            session.intake_mode == "ai"
            and session.language is not None
            and session.description is not None
            and session.category_code is not None
            and session.category_label is not None
            and session.urgency is not None
        ):
            assert_valid_transition(session.state, ConversationState.CONFIRMATION)
            updated = session.model_copy(
                update={
                    "state": ConversationState.CONFIRMATION,
                    "location": cleaned,
                    "return_to_confirmation": False,
                    "updated_at": now,
                }
            )
            await self._store.save(updated)
            return self._build_review_action(event.chat_id, updated)

        assert_valid_transition(session.state, ConversationState.URGENCY)
        updated = session.model_copy(
            update={
                "state": ConversationState.URGENCY,
                "location": cleaned,
                "return_to_confirmation": False,
                "updated_at": now,
            }
        )
        await self._store.save(updated)
        return OutgoingTelegramAction(
            chat_id=event.chat_id,
            text=urgency_prompt(lang),
            keyboard=urgency_keyboard(lang),
        )

    async def _step_urgency(
        self,
        event: IncomingTelegramEvent,
        *,
        session: ConversationSession,
        lang: Language,
    ) -> OutgoingTelegramAction:
        if event.event_type != IncomingTelegramEventType.CALLBACK or not (
            event.callback_data and event.callback_data.startswith("urg:")
        ):
            return OutgoingTelegramAction(
                chat_id=event.chat_id,
                text=invalid_step_input_prompt(lang),
                keyboard=urgency_keyboard(lang),
                callback_answer_text=(
                    "Invalid option"
                    if event.event_type == IncomingTelegramEventType.CALLBACK
                    else None
                ),
            )

        urg_code = event.callback_data.removeprefix("urg:")
        try:
            selected_urgency = UrgencyLevel(urg_code)
        except ValueError:
            return OutgoingTelegramAction(
                chat_id=event.chat_id,
                text=invalid_step_input_prompt(lang),
                keyboard=urgency_keyboard(lang),
                callback_answer_text="Unsupported urgency",
            )

        now = self._clock.now_utc()
        assert_valid_transition(session.state, ConversationState.CONFIRMATION)
        updated = session.model_copy(
            update={
                "state": ConversationState.CONFIRMATION,
                "urgency": selected_urgency,
                "return_to_confirmation": False,
                "updated_at": now,
            }
        )
        await self._store.save(updated)
        return self._build_review_action(event.chat_id, updated, callback_answer="Urgency selected")

    async def _step_confirmation(
        self,
        event: IncomingTelegramEvent,
        *,
        session: ConversationSession,
        lang: Language,
        request_id: str | None,
    ) -> OutgoingTelegramAction:
        if event.event_type != IncomingTelegramEventType.CALLBACK or not event.callback_data:
            return self._build_review_action(event.chat_id, session)

        cb = event.callback_data
        now = self._clock.now_utc()

        if cb == "action:confirm":
            if (
                session.language is None
                or session.category_code is None
                or session.description is None
                or session.location is None
                or session.urgency is None
            ):
                return OutgoingTelegramAction(
                    chat_id=event.chat_id,
                    text=invalid_step_input_prompt(lang),
                    callback_answer_text="Incomplete draft",
                )

            record = await self._intake_service.submit_confirmed_complaint(
                originating_channel=Channel.TELEGRAM,
                channel_user_ref=event.user_key,
                language=session.language,
                category_code=session.category_code,
                subcategory_code=session.subcategory_code,
                description=session.description,
                location=session.location,
                urgency=session.urgency,
                idempotency_key=session.submission_idempotency_key,
                ai_decision_id=session.ai_decision_id,
                original_message=session.original_message,
                classification_confidence=session.classification_confidence,
                request_id=request_id,
            )
            assert_valid_transition(session.state, ConversationState.COMPLETED)
            completed = session.clear_draft(
                now=now,
                next_state=ConversationState.COMPLETED,
                completed_complaint_id=record.complaint_id,
            )
            await self._store.save(completed)
            return OutgoingTelegramAction(
                chat_id=event.chat_id,
                text=completion_message(lang, record.complaint_id),
                callback_answer_text="Submitted",
            )

        if cb == "action:cancel":
            assert_valid_transition(session.state, ConversationState.CANCELLED)
            cancelled = session.clear_draft(
                now=now,
                next_state=ConversationState.CANCELLED,
            )
            await self._store.save(cancelled)
            return OutgoingTelegramAction(
                chat_id=event.chat_id,
                text=cancelled_message(lang),
                callback_answer_text="Cancelled",
            )

        if cb == "action:edit":
            return OutgoingTelegramAction(
                chat_id=event.chat_id,
                text=edit_field_prompt(lang),
                keyboard=edit_menu_keyboard(lang),
                callback_answer_text="Choose field",
            )

        if cb == "edit:back":
            return self._build_review_action(event.chat_id, session, callback_answer="Review")

        edit_targets: dict[str, tuple[ConversationState, str, KeyboardMarkupSpec | None]] = {
            "edit:description": (ConversationState.DESCRIPTION, description_prompt(lang), None),
            "edit:category": (
                ConversationState.CATEGORY,
                category_prompt(lang),
                category_keyboard(await self._complaint_service.list_categories(), lang),
            ),
            "edit:location": (ConversationState.LOCATION, location_prompt(lang), None),
            "edit:urgency": (
                ConversationState.URGENCY,
                urgency_prompt(lang),
                urgency_keyboard(lang),
            ),
            "edit:language": (
                ConversationState.LANGUAGE_SELECTION,
                welcome_language_prompt(),
                language_keyboard(),
            ),
        }
        if cb in edit_targets:
            target_state, prompt_text, markup = edit_targets[cb]
            assert_valid_transition(session.state, target_state)
            updated = session.model_copy(
                update={
                    "state": target_state,
                    "return_to_confirmation": target_state != ConversationState.URGENCY,
                    "updated_at": now,
                }
            )
            await self._store.save(updated)
            return OutgoingTelegramAction(
                chat_id=event.chat_id,
                text=prompt_text,
                keyboard=markup,
                callback_answer_text="Editing",
            )

        return OutgoingTelegramAction(
            chat_id=event.chat_id,
            text=invalid_step_input_prompt(lang),
            keyboard=confirmation_keyboard(lang),
            callback_answer_text="Invalid option",
        )

    def _build_review_action(
        self,
        chat_id: str,
        session: ConversationSession,
        *,
        callback_answer: str | None = None,
    ) -> OutgoingTelegramAction:
        lang = session.language or Language.EN
        if (
            session.category_label is None
            or session.description is None
            or session.location is None
            or session.urgency is None
        ):
            return OutgoingTelegramAction(
                chat_id=chat_id,
                text=idle_prompt(lang),
                callback_answer_text=callback_answer,
            )
        return OutgoingTelegramAction(
            chat_id=chat_id,
            text=review_card_message(
                language=lang,
                category_label=session.category_label,
                description=session.description,
                location=session.location,
                urgency=session.urgency,
                original_message=session.original_message,
                ai_summary=session.ai_summary,
                missing_fields=session.missing_fields,
                requires_human_review=bool(session.ai_requires_human_review),
                identity_hiding_required=bool(session.ai_identity_hiding),
            ),
            keyboard=confirmation_keyboard(lang),
            callback_answer_text=callback_answer,
        )

    async def _step_clarification(
        self,
        event: IncomingTelegramEvent,
        *,
        session: ConversationSession,
        lang: Language,
        request_id: str | None = None,
    ) -> OutgoingTelegramAction | _PendingTelegramAITriage:
        if event.event_type == IncomingTelegramEventType.CALLBACK:
            return OutgoingTelegramAction(
                chat_id=event.chat_id,
                text=invalid_step_input_prompt(lang),
                callback_answer_text="Text required",
            )
        if event.event_type != IncomingTelegramEventType.TEXT:
            return OutgoingTelegramAction(
                chat_id=event.chat_id,
                text=unsupported_message_type_prompt(lang),
            )

        cleaned_answer = (event.text or "").strip()
        pending_field = session.pending_clarification_field
        if not cleaned_answer:
            err_code = "empty_location" if pending_field == "location" else "empty_description"
            return OutgoingTelegramAction(
                chat_id=event.chat_id,
                text=validation_feedback(
                    lang,
                    error_code=err_code,
                    min_length=1,
                    max_length=self._settings.complaint_description_max_length,
                ),
            )
        if len(cleaned_answer) > self._settings.complaint_description_max_length:
            return OutgoingTelegramAction(
                chat_id=event.chat_id,
                text=validation_feedback(
                    lang,
                    error_code="description_too_long",
                    min_length=self._settings.complaint_description_min_length,
                    max_length=self._settings.complaint_description_max_length,
                ),
            )

        known_location = session.location
        if pending_field == "location":
            try:
                known_location = self._complaint_service.validate_location(cleaned_answer)
            except ValidationAppError as exc:
                return OutgoingTelegramAction(
                    chat_id=event.chat_id,
                    text=validation_feedback(
                        lang,
                        error_code=exc.code,
                        min_length=self._settings.complaint_location_min_length,
                        max_length=self._settings.complaint_location_max_length,
                    ),
                )

        known_duration = (
            cleaned_answer
            if pending_field in {"reported_duration", "duration"}
            else session.reported_duration
        )

        base_text = session.description or session.original_message or ""
        if not base_text or base_text == cleaned_answer:
            combined_text = cleaned_answer
        else:
            label = pending_field or "detail"
            combined_text = f"{base_text}\nClarification ({label}): {cleaned_answer}"
            if len(combined_text) > self._settings.complaint_description_max_length:
                combined_text = combined_text[: self._settings.complaint_description_max_length]

        if self._ai_triage_service is None:
            return await self._fallback_to_manual_category(
                event,
                session=session,
                lang=lang,
                raw_message=combined_text,
                original_message=session.original_message or base_text,
                known_location=known_location,
            )

        asked = (pending_field,) if pending_field else ()
        return _PendingTelegramAITriage(
            session_snapshot=session,
            raw_message=combined_text,
            known_location=known_location,
            known_duration=known_duration,
            asked_fields=asked,
            request_id=request_id,
            original_message=session.original_message or base_text,
        )

    async def _run_ai_triage_flow(
        self,
        event: IncomingTelegramEvent,
        *,
        session: ConversationSession,
        raw_message: str,
        known_location: str | None,
        known_duration: str | None,
        asked_fields: tuple[str, ...],
        request_id: str | None,
    ) -> OutgoingTelegramAction:
        original_msg = session.original_message or raw_message
        if self._ai_triage_service is None:
            return await self._fallback_to_manual_category(
                event,
                session=session,
                lang=session.language or Language.EN,
                raw_message=raw_message,
                original_message=original_msg,
                known_location=known_location,
            )
        result = await self._intake_service.run_channel_ai_triage(
            channel=Channel.TELEGRAM,
            user_key=event.user_key,
            message=raw_message,
            language_hint=session.language,
            known_location=known_location,
            known_duration=known_duration,
            clarification_count=session.clarification_count,
            asked_fields=asked_fields,
            ai_triage_override=self._ai_triage_service,
            request_id=request_id,
        )
        return await self._finalize_ai_triage_flow(
            event,
            session=session,
            result=result,
            raw_message=raw_message,
            known_location=known_location,
            known_duration=known_duration,
            original_message=original_msg,
        )

    async def _finalize_ai_triage_flow(
        self,
        event: IncomingTelegramEvent,
        *,
        session: ConversationSession,
        result: AITriageResult | None,
        raw_message: str,
        known_location: str | None,
        known_duration: str | None,
        original_message: str,
    ) -> OutgoingTelegramAction:
        now = self._clock.now_utc()
        original_msg = session.original_message or original_message
        if result is None:
            return await self._fallback_to_manual_category(
                event,
                session=session,
                lang=session.language or Language.EN,
                raw_message=raw_message,
                original_message=original_msg,
                known_location=known_location,
            )
        detected_lang = result.detected_language

        if (
            result.status in {AIExecutionStatus.DISABLED, AIExecutionStatus.FALLBACK_TO_MANUAL}
            or result.fallback_to_manual
        ):
            return await self._fallback_to_manual_category(
                event,
                session=session,
                lang=detected_lang,
                raw_message=raw_message,
                original_message=original_msg,
                known_location=known_location,
            )

        extracted = result.extraction
        extracted_loc_text: str | None = known_location
        if extracted_loc_text is None and extracted is not None and extracted.location.is_usable():
            extracted_loc_text = extracted.location.formatted()

        valid_loc: str | None = None
        if extracted_loc_text is not None:
            try:
                valid_loc = self._complaint_service.validate_location(extracted_loc_text)
            except ValidationAppError:
                valid_loc = None

        extracted_dur = known_duration or (extracted.reported_duration if extracted else None)
        extracted_summary = extracted.summary if extracted else None
        extracted_missing = extracted.missing_information if extracted else ()

        if (
            result.status == AIExecutionStatus.NEEDS_CLARIFICATION
            and result.clarification is not None
        ):
            assert_valid_transition(session.state, ConversationState.CLARIFICATION)
            updated = session.model_copy(
                update={
                    "state": ConversationState.CLARIFICATION,
                    "intake_mode": "ai",
                    "language": detected_lang,
                    "description": raw_message,
                    "original_message": original_msg,
                    "ai_summary": extracted_summary,
                    "location": valid_loc,
                    "reported_duration": extracted_dur,
                    "missing_fields": extracted_missing,
                    "pending_clarification_field": result.clarification.field,
                    "clarification_count": result.clarification_count,
                    "return_to_confirmation": False,
                    "updated_at": now,
                }
            )
            await self._store.save(updated)
            return OutgoingTelegramAction(
                chat_id=event.chat_id,
                text=ai_clarification_prompt(detected_lang, result.clarification.question),
            )

        try:
            valid_desc = self._complaint_service.validate_description(raw_message)
        except ValidationAppError as exc:
            updated = session.model_copy(
                update={
                    "state": ConversationState.DESCRIPTION,
                    "intake_mode": "manual",
                    "language": detected_lang,
                    "original_message": original_msg,
                    "pending_clarification_field": None,
                    "updated_at": now,
                }
            )
            await self._store.save(updated)
            return OutgoingTelegramAction(
                chat_id=event.chat_id,
                text=validation_feedback(
                    detected_lang,
                    error_code=exc.code,
                    min_length=self._settings.complaint_description_min_length,
                    max_length=self._settings.complaint_description_max_length,
                ),
            )

        resolved_cat = None
        if (
            result.classification is not None
            and result.classification.validated_against_master_data
            and result.classification.category_code is not None
        ):
            if result.classification.subcategory_code:
                resolved_cat = await self._complaint_service.resolve_category(
                    result.classification.category_code,
                    subcategory_code=result.classification.subcategory_code,
                )
            if resolved_cat is None:
                resolved_cat = await self._complaint_service.resolve_category(
                    result.classification.category_code
                )

        urgency_val = extracted.urgency if extracted else UrgencyLevel.NORMAL
        decision = result.policy_decision
        decision_id_str = str(decision.decision_id) if decision is not None else None
        req_human_review = bool(decision.requires_human_review) if decision is not None else True
        identity_hiding = bool(decision.identity_hiding_required) if decision is not None else False

        base_updates = {
            "intake_mode": "ai",
            "language": detected_lang,
            "description": valid_desc,
            "original_message": original_msg,
            "ai_summary": extracted_summary,
            "ai_decision_id": decision_id_str,
            "ai_requires_human_review": req_human_review,
            "ai_identity_hiding": identity_hiding,
            "missing_fields": extracted_missing,
            "pending_clarification_field": None,
            "clarification_count": result.clarification_count,
            "reported_duration": extracted_dur,
            "category_code": resolved_cat.code if resolved_cat is not None else None,
            "subcategory_code": (
                resolved_cat.subcategory_code if resolved_cat is not None else None
            ),
            "category_label": (
                resolved_cat.label_for(detected_lang) if resolved_cat is not None else None
            ),
            "classification_confidence": (
                result.classification.confidence if result.classification is not None else None
            ),
            "location": valid_loc,
            "urgency": urgency_val,
            "return_to_confirmation": False,
            "updated_at": now,
        }

        if resolved_cat is None:
            assert_valid_transition(session.state, ConversationState.CATEGORY)
            updated = session.model_copy(
                update={**base_updates, "state": ConversationState.CATEGORY}
            )
            await self._store.save(updated)
            return OutgoingTelegramAction(
                chat_id=event.chat_id,
                text=category_prompt(detected_lang),
                keyboard=category_keyboard(
                    await self._complaint_service.list_categories(),
                    detected_lang,
                ),
            )

        if valid_loc is None:
            assert_valid_transition(session.state, ConversationState.LOCATION)
            updated = session.model_copy(
                update={**base_updates, "state": ConversationState.LOCATION}
            )
            await self._store.save(updated)
            return OutgoingTelegramAction(
                chat_id=event.chat_id,
                text=location_prompt(detected_lang),
            )

        assert_valid_transition(session.state, ConversationState.CONFIRMATION)
        updated = session.model_copy(
            update={**base_updates, "state": ConversationState.CONFIRMATION}
        )
        await self._store.save(updated)
        return self._build_review_action(event.chat_id, updated)

    async def _fallback_to_manual_category(
        self,
        event: IncomingTelegramEvent,
        *,
        session: ConversationSession,
        lang: Language,
        raw_message: str,
        original_message: str | None = None,
        known_location: str | None = None,
    ) -> OutgoingTelegramAction:
        now = self._clock.now_utc()
        orig = original_message or raw_message
        try:
            valid_desc = self._complaint_service.validate_description(raw_message)
        except ValidationAppError as exc:
            updated = session.model_copy(
                update={
                    "state": ConversationState.DESCRIPTION,
                    "intake_mode": "manual",
                    "language": lang,
                    "original_message": orig,
                    "pending_clarification_field": None,
                    "updated_at": now,
                }
            )
            await self._store.save(updated)
            notice = ai_fallback_manual_notice(lang)
            err_text = validation_feedback(
                lang,
                error_code=exc.code,
                min_length=self._settings.complaint_description_min_length,
                max_length=self._settings.complaint_description_max_length,
            )
            return OutgoingTelegramAction(
                chat_id=event.chat_id,
                text=f"{notice}\n\n{err_text}",
            )

        assert_valid_transition(session.state, ConversationState.CATEGORY)
        updated = session.model_copy(
            update={
                "state": ConversationState.CATEGORY,
                "intake_mode": "manual",
                "language": lang,
                "description": valid_desc,
                "original_message": orig,
                "location": known_location,
                "pending_clarification_field": None,
                "return_to_confirmation": False,
                "updated_at": now,
            }
        )
        await self._store.save(updated)
        notice = ai_fallback_manual_notice(lang)
        return OutgoingTelegramAction(
            chat_id=event.chat_id,
            text=f"{notice}\n\n{category_prompt(lang)}",
            keyboard=category_keyboard(await self._complaint_service.list_categories(), lang),
        )

    async def _keyboard_for_state(
        self,
        state: ConversationState,
        lang: Language,
    ) -> KeyboardMarkupSpec | None:
        if state == ConversationState.LANGUAGE_SELECTION:
            return language_keyboard()
        if state == ConversationState.CATEGORY:
            return category_keyboard(await self._complaint_service.list_categories(), lang)
        if state == ConversationState.URGENCY:
            return urgency_keyboard(lang)
        if state == ConversationState.CONFIRMATION:
            return confirmation_keyboard(lang)
        return None
