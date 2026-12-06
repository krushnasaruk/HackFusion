"""Channel notification transport adapters (In-App, Telegram, WhatsApp, Email/SMS stubs)."""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Protocol
from uuid import uuid4

from app.channels.whatsapp.client import (
    WhatsAppCloudTransport,
    WhatsAppTransportError,
)
from app.channels.whatsapp.templates import APPROVED_WHATSAPP_TEMPLATES
from app.models.enums import Language, NotificationChannel
from app.models.phase8 import NotificationRecord


@dataclass(frozen=True, slots=True)
class ChannelDeliveryOutcome:
    """Normalized delivery outcome returned by a channel notification sender."""

    accepted: bool
    provider_message_id: str | None = None
    error_code: str | None = None
    error_detail: str | None = None
    retryable: bool = False
    skipped: bool = False


class ExternalNotificationSender(Protocol):
    """Protocol for delivering a rendered notification over a specific channel."""

    channel: NotificationChannel

    async def send(self, record: NotificationRecord) -> ChannelDeliveryOutcome:
        """Attempt delivery of a single notification record."""
        ...


class InAppNotificationSender:
    """Durable in-app notification inbox delivery (always ready once persisted in DB)."""

    channel = NotificationChannel.IN_APP

    async def send(self, record: NotificationRecord) -> ChannelDeliveryOutcome:
        """Confirm in-app delivery immediately without external network I/O."""
        return ChannelDeliveryOutcome(
            accepted=True,
            provider_message_id=f"inapp.{record.notification_id}",
        )


TelegramDispatchCallable = Callable[[str, str], Awaitable[str | None]]


class TelegramNotificationSender:
    """Telegram outbound notification sender using injected Bot/mock callable."""

    channel = NotificationChannel.TELEGRAM

    def __init__(self, dispatcher: TelegramDispatchCallable | None = None) -> None:
        self._dispatcher = dispatcher

    async def send(self, record: NotificationRecord) -> ChannelDeliveryOutcome:
        """Dispatch Telegram message cleanly via injected transport, or report unavailable."""
        if self._dispatcher is None:
            return ChannelDeliveryOutcome(
                accepted=False,
                skipped=True,
                error_code="telegram_outbound_not_configured",
                error_detail="Telegram outbound sender is not active in this runtime.",
                retryable=False,
            )
        try:
            msg_id = await self._dispatcher(record.recipient_user_ref, record.body)
            return ChannelDeliveryOutcome(
                accepted=True,
                provider_message_id=msg_id or f"tg.{uuid4().hex[:12]}",
            )
        except Exception as exc:
            return ChannelDeliveryOutcome(
                accepted=False,
                error_code="telegram_delivery_failed",
                error_detail=type(exc).__name__,
                retryable=True,
            )


class WhatsAppNotificationSender:
    """WhatsApp Cloud API notification sender preferring approved templates."""

    channel = NotificationChannel.WHATSAPP

    def __init__(self, transport: WhatsAppCloudTransport | None = None) -> None:
        self._transport = transport

    async def send(self, record: NotificationRecord) -> ChannelDeliveryOutcome:
        """Dispatch approved WhatsApp template via configured Cloud API or mock transport."""
        if self._transport is None:
            return ChannelDeliveryOutcome(
                accepted=False,
                skipped=True,
                error_code="whatsapp_transport_not_configured",
                error_detail="WhatsApp outbound transport is not configured.",
                retryable=False,
            )
        tmpl_name = str(record.metadata.get("whatsapp_template_name") or "grievance_status_update")
        lang_codes = APPROVED_WHATSAPP_TEMPLATES.get(
            tmpl_name,
            {Language.EN: "en_US", Language.HI: "hi", Language.MR: "mr"},
        )
        lang_code = lang_codes.get(record.language, "en_US")
        raw_params = record.metadata.get("whatsapp_params")
        params = (
            tuple(str(p) for p in raw_params)
            if isinstance(raw_params, list | tuple)
            else (record.complaint_id or "update", record.delivery_status.value)
        )
        try:
            result = await self._transport.send_template(
                to_wa_id=record.recipient_user_ref,
                template_name=tmpl_name,
                language_code=lang_code,
                body_parameters=params,
            )
            return ChannelDeliveryOutcome(
                accepted=result.accepted,
                provider_message_id=result.provider_message_id,
            )
        except WhatsAppTransportError as exc:
            return ChannelDeliveryOutcome(
                accepted=False,
                error_code=exc.error_code,
                error_detail=str(exc),
                retryable=exc.retryable,
            )


class EmailNotificationSender:
    """Interface stub for future institutional SMTP/API email notifications."""

    channel = NotificationChannel.EMAIL

    async def send(self, record: NotificationRecord) -> ChannelDeliveryOutcome:
        """Report explicitly that external Email transport is not configured yet."""
        _ = record
        return ChannelDeliveryOutcome(
            accepted=False,
            skipped=True,
            error_code="email_provider_not_configured",
            error_detail="External email provider is reserved for deployment configuration.",
            retryable=False,
        )


class SMSNotificationSender:
    """Interface stub for future SMS gateway notifications."""

    channel = NotificationChannel.SMS

    async def send(self, record: NotificationRecord) -> ChannelDeliveryOutcome:
        """Report explicitly that external SMS gateway is not configured yet."""
        _ = record
        return ChannelDeliveryOutcome(
            accepted=False,
            skipped=True,
            error_code="sms_provider_not_configured",
            error_detail="External SMS gateway is reserved for deployment configuration.",
            retryable=False,
        )
