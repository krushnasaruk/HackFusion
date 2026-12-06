"""Adapter connecting WhatsAppUpdateHandler and WhatsAppCloudTransport."""

from __future__ import annotations

import logging
from collections.abc import Mapping
from typing import Any

from app.channels.whatsapp.client import (
    WhatsAppCloudTransport,
    WhatsAppTransportError,
)
from app.channels.whatsapp.handlers import (
    WhatsAppUpdateHandler,
    WhatsAppWebhookProcessSummary,
)
from app.core.logging import APP_LOGGER_NAME
from app.core.security import mask_phone

_wa_adapter_logger = logging.getLogger(f"{APP_LOGGER_NAME}.whatsapp.adapter")


class WhatsAppCloudAdapter:
    """High-level adapter driving inbound webhook processing and safe outbound sends."""

    def __init__(
        self,
        *,
        handler: WhatsAppUpdateHandler,
        transport: WhatsAppCloudTransport | None = None,
    ) -> None:
        self._handler = handler
        self._transport = transport

    async def process_webhook(
        self,
        payload: Mapping[str, Any],
        *,
        request_id: str | None = None,
        deliver_replies: bool = True,
    ) -> WhatsAppWebhookProcessSummary:
        """Process inbound webhook payload and dispatch replies via configured transport."""
        summary = await self._handler.process_webhook_payload(payload, request_id=request_id)
        if deliver_replies and self._transport is not None:
            for action in summary.actions:
                try:
                    if action.template_name:
                        await self._transport.send_template(
                            to_wa_id=action.to_wa_id,
                            template_name=action.template_name,
                            language_code=action.language_code or "en_US",
                            body_parameters=action.body_parameters,
                        )
                    else:
                        await self._transport.send_text(
                            to_wa_id=action.to_wa_id,
                            text=action.text,
                        )
                except WhatsAppTransportError as exc:
                    _wa_adapter_logger.warning(
                        "Failed outbound WhatsApp reply",
                        extra={
                            "context": {
                                "to_masked": mask_phone(action.to_wa_id),
                                "error_code": exc.error_code,
                            }
                        },
                    )
        return summary
