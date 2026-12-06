"""FastAPI webhook router for fail-closed WhatsApp Business Cloud API intake."""

from __future__ import annotations

import hmac
import json
from typing import Any

from fastapi import APIRouter, Header, Query, Request
from fastapi.responses import PlainTextResponse
from pydantic import BaseModel

from app.api.dependencies import get_container
from app.core.errors import AuthenticationError, ServiceUnavailableError, ValidationAppError
from app.core.logging import request_id_var
from app.core.security import verify_whatsapp_signature


class WhatsAppWebhookAck(BaseModel):
    """Sanitized response confirming WhatsApp webhook acceptance."""

    accepted: bool
    messages_processed: int
    statuses_updated: int
    deduplicated_events: int
    failed_events: int
    actions_generated: int


def build_whatsapp_webhook_router() -> APIRouter:
    """Build Meta Cloud API verification and HMAC-signed POST webhook routes."""
    router = APIRouter(prefix="/channels/whatsapp", tags=["whatsapp"])

    @router.get("/webhook", response_class=PlainTextResponse)
    async def verify_whatsapp_webhook(
        request: Request,
        hub_mode: str | None = Query(default=None, alias="hub.mode"),
        hub_verify_token: str | None = Query(default=None, alias="hub.verify_token"),
        hub_challenge: str | None = Query(default=None, alias="hub.challenge"),
    ) -> PlainTextResponse:
        container = get_container(request)
        settings = container.settings
        if not settings.whatsapp_enabled or settings.whatsapp_provider == "disabled":
            raise ServiceUnavailableError(
                "WhatsApp channel is disabled.",
                code="whatsapp_channel_disabled",
            )
        if settings.whatsapp_verify_token is None:
            raise ServiceUnavailableError(
                "WhatsApp webhook verification token is not configured.",
                code="whatsapp_verify_token_missing",
            )
        expected = settings.whatsapp_verify_token.get_secret_value().strip()
        if (
            hub_mode != "subscribe"
            or not hub_verify_token
            or not hub_challenge
            or not hmac.compare_digest(hub_verify_token, expected)
        ):
            raise AuthenticationError(
                "Invalid WhatsApp webhook verification token.",
                code="invalid_whatsapp_verify_token",
            )
        return PlainTextResponse(content=hub_challenge, status_code=200)

    @router.post("/webhook", response_model=WhatsAppWebhookAck)
    async def receive_whatsapp_webhook(
        request: Request,
        x_hub_signature_256: str | None = Header(default=None),
    ) -> WhatsAppWebhookAck:
        container = get_container(request)
        settings = container.settings
        if not settings.whatsapp_enabled or settings.whatsapp_provider == "disabled":
            raise ServiceUnavailableError(
                "WhatsApp channel is disabled.",
                code="whatsapp_channel_disabled",
            )

        raw_body = await request.body()
        if settings.whatsapp_webhook_signature_required:
            if settings.whatsapp_app_secret is None:
                raise ServiceUnavailableError(
                    "WhatsApp app secret is not configured for signature verification.",
                    code="whatsapp_app_secret_missing",
                )
            app_secret = settings.whatsapp_app_secret.get_secret_value().strip()
            if not verify_whatsapp_signature(
                raw_body=raw_body,
                signature_header=x_hub_signature_256,
                app_secret=app_secret,
            ):
                if container.ops_tracker is not None:
                    container.ops_tracker.record_webhook_failure("invalid_whatsapp_signature")
                raise AuthenticationError(
                    "Invalid WhatsApp webhook signature.",
                    code="invalid_whatsapp_signature",
                )

        try:
            payload: Any = json.loads(raw_body.decode("utf-8"))
        except (ValueError, UnicodeDecodeError) as exc:
            if container.ops_tracker is not None:
                container.ops_tracker.record_webhook_failure("invalid_json_payload")
            raise ValidationAppError(
                "Invalid JSON payload received on WhatsApp webhook.",
                code="invalid_webhook_payload",
            ) from exc

        if not isinstance(payload, dict):
            raise ValidationAppError(
                "WhatsApp webhook payload must be a JSON object.",
                code="invalid_webhook_payload",
            )

        req_id = getattr(request.state, "request_id", None) or request_id_var.get()
        summary = await container.whatsapp_adapter.process_webhook(
            payload,
            request_id=req_id,
            deliver_replies=True,
        )
        if (
            summary.stale_events > 0
            and summary.messages_processed == 0
            and summary.statuses_updated == 0
            and summary.deduplicated_events == 0
        ):
            if container.ops_tracker is not None:
                container.ops_tracker.record_webhook_failure("whatsapp_webhook_timestamp_expired")
            raise AuthenticationError(
                "WhatsApp webhook message timestamp is outside the allowed replay window.",
                code="whatsapp_webhook_timestamp_expired",
            )
        if summary.failed_events > 0 and container.ops_tracker is not None:
            container.ops_tracker.record_webhook_failure("message_processing_failed")

        return WhatsAppWebhookAck(
            accepted=True,
            messages_processed=summary.messages_processed,
            statuses_updated=summary.statuses_updated,
            deduplicated_events=summary.deduplicated_events,
            failed_events=summary.failed_events,
            actions_generated=len(summary.actions),
        )

    return router
