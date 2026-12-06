"""Telegram PTB handler registration and FastAPI webhook router."""

from __future__ import annotations

import hashlib
import hmac
import json
from typing import Annotated, Any

from fastapi import APIRouter, Depends, Header, Request
from pydantic import BaseModel
from telegram import Update
from telegram.ext import (
    Application,
    CallbackQueryHandler,
    CommandHandler,
    ContextTypes,
    MessageHandler,
    filters,
)

from app.api.dependencies import get_app_settings, get_container, get_telegram_adapter
from app.channels.telegram.adapter import TelegramBotAdapter
from app.core.config import Settings
from app.core.errors import AuthenticationError, ServiceUnavailableError, ValidationAppError
from app.core.logging import request_id_var
from app.models.enums import Channel, WebhookProcessingStatus
from app.models.phase8 import WebhookEventRecord


class TelegramWebhookAck(BaseModel):
    """Sanitized response acknowledging webhook update processing."""

    accepted: bool
    actions_generated: int


def register_ptb_handlers(
    application: Application[Any, Any, Any, Any, Any, Any],
    adapter: TelegramBotAdapter,
) -> None:
    """Register Telegram commands, callbacks, and message handlers on PTB Application."""

    async def _dispatch(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        _ = context
        await adapter.process_update(update, deliver_replies=True)

    for cmd in ("start", "triage", "cancel", "help", "status", "language"):
        application.add_handler(CommandHandler(cmd, _dispatch))
    application.add_handler(CallbackQueryHandler(_dispatch))
    application.add_handler(MessageHandler(filters.ALL, _dispatch))


def build_telegram_webhook_router() -> APIRouter:
    """Build FastAPI router for fail-closed Telegram webhook intake."""
    router = APIRouter(prefix="/channels/telegram", tags=["telegram"])

    @router.post("/webhook", response_model=TelegramWebhookAck)
    async def telegram_webhook(
        request: Request,
        settings: Annotated[Settings, Depends(get_app_settings)],
        adapter: Annotated[TelegramBotAdapter, Depends(get_telegram_adapter)],
        x_telegram_bot_api_secret_token: Annotated[str | None, Header()] = None,
    ) -> TelegramWebhookAck:
        if settings.telegram_webhook_secret is None:
            raise ServiceUnavailableError(
                "Telegram webhook secret is not configured.",
                code="telegram_webhook_not_configured",
            )
        expected_secret = settings.telegram_webhook_secret.get_secret_value()
        container = get_container(request)
        if not x_telegram_bot_api_secret_token or not hmac.compare_digest(
            x_telegram_bot_api_secret_token, expected_secret
        ):
            container.ops_tracker.record_webhook_failure("invalid_telegram_webhook_secret")
            raise AuthenticationError(
                "Invalid Telegram webhook secret token.",
                code="invalid_webhook_secret",
            )

        raw_body = await request.body()
        if len(raw_body) > settings.telegram_webhook_max_bytes:
            raise ValidationAppError(
                "Telegram webhook payload exceeds configured maximum size.",
                code="webhook_payload_too_large",
            )

        try:
            payload: Any = json.loads(raw_body.decode("utf-8"))
        except (ValueError, UnicodeDecodeError) as exc:
            container.ops_tracker.record_webhook_failure("invalid_telegram_webhook_json")
            raise ValidationAppError(
                "Invalid JSON payload received on Telegram webhook.",
                code="invalid_webhook_payload",
            ) from exc
        if not isinstance(payload, dict):
            raise ValidationAppError(
                "Telegram webhook payload must be a JSON object.",
                code="invalid_webhook_payload",
            )

        update_id = payload.get("update_id")
        is_valid_update_id = isinstance(update_id, int) and not isinstance(update_id, bool)
        dedupe_id = (
            f"tg:{update_id}"
            if is_valid_update_id
            else f"tg:hash:{hashlib.sha256(raw_body).hexdigest()[:32]}"
        )
        now = container.clock.now_utc()
        p_hash = hashlib.sha256(
            json.dumps(payload, sort_keys=True, default=str).encode("utf-8")
        ).hexdigest()
        claimed = await container.webhook_event_repository.try_claim_event(
            WebhookEventRecord(
                channel=Channel.TELEGRAM,
                external_message_id=dedupe_id,
                event_kind="inbound_message",
                channel_user_key_masked="telegram_update",
                payload_hash=p_hash,
                processing_status=WebhookProcessingStatus.RECEIVED,
                received_at=now,
            )
        )
        if not claimed:
            return TelegramWebhookAck(accepted=True, actions_generated=0)

        req_id = getattr(request.state, "request_id", None) or request_id_var.get()
        try:
            actions = await adapter.process_raw_payload(
                payload,
                request_id=req_id,
                deliver_replies=True,
            )
        except Exception as exc:
            await container.webhook_event_repository.update_status(
                channel=Channel.TELEGRAM,
                external_message_id=dedupe_id,
                event_kind="inbound_message",
                status=WebhookProcessingStatus.FAILED.value,
                error_code=getattr(exc, "code", type(exc).__name__),
                processed_at=container.clock.now_utc(),
            )
            container.ops_tracker.record_webhook_failure(
                getattr(exc, "code", "telegram_webhook_processing_error")
            )
            raise
        await container.webhook_event_repository.update_status(
            channel=Channel.TELEGRAM,
            external_message_id=dedupe_id,
            event_kind="inbound_message",
            status=WebhookProcessingStatus.PROCESSED.value,
            processed_at=container.clock.now_utc(),
        )
        return TelegramWebhookAck(accepted=True, actions_generated=len(actions))

    return router
