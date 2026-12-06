"""WhatsApp Business Cloud API HTTP transport and test doubles with bounded retry handling."""

from __future__ import annotations

import asyncio
import logging
from dataclasses import dataclass
from typing import Any, Protocol
from uuid import uuid4

import httpx
from pydantic import SecretStr

from app.core.logging import APP_LOGGER_NAME
from app.core.security import mask_phone

_wa_client_logger = logging.getLogger(f"{APP_LOGGER_NAME}.whatsapp.client")


class WhatsAppTransportError(RuntimeError):
    """Normalized outbound WhatsApp Cloud API delivery failure without exposing tokens."""

    def __init__(
        self,
        message: str,
        *,
        error_code: str = "whatsapp_delivery_failed",
        status_code: int | None = None,
        retryable: bool = False,
    ) -> None:
        super().__init__(message)
        self.error_code = error_code
        self.status_code = status_code
        self.retryable = retryable


class WhatsAppRateLimitError(WhatsAppTransportError):
    """Raised when Meta Graph API throttles outbound WhatsApp requests (HTTP 429)."""

    def __init__(self, *, retry_after_seconds: float | None = None) -> None:
        super().__init__(
            "WhatsApp Cloud API rate limit encountered.",
            error_code="whatsapp_rate_limited",
            status_code=429,
            retryable=True,
        )
        self.retry_after_seconds = retry_after_seconds


@dataclass(frozen=True, slots=True)
class WhatsAppSendResult:
    """Normalized provider response returned after outbound message acceptance."""

    provider_message_id: str
    accepted: bool
    status_code: int = 200
    payload: dict[str, Any] | None = None


class WhatsAppCloudTransport(Protocol):
    """Protocol abstracting Meta WhatsApp Business Cloud API transport."""

    async def send_text(
        self,
        *,
        to_wa_id: str,
        text: str,
    ) -> WhatsAppSendResult:
        """Send a plain text customer-service reply to a WhatsApp user."""
        ...

    async def send_template(
        self,
        *,
        to_wa_id: str,
        template_name: str,
        language_code: str,
        body_parameters: tuple[str, ...],
    ) -> WhatsAppSendResult:
        """Send a pre-approved Meta WhatsApp template message."""
        ...


@dataclass(frozen=True, slots=True)
class RecordedWhatsAppOutbound:
    """Captured outbound WhatsApp payload used in MockWhatsAppTransport assertions."""

    kind: str
    to_wa_id: str
    text: str | None
    template_name: str | None
    language_code: str | None
    body_parameters: tuple[str, ...]
    provider_message_id: str


class MockWhatsAppTransport:
    """Credential-free mock WhatsApp transport recording outbound calls without network I/O."""

    def __init__(self, *, fail_next_attempts: int = 0, always_fail: bool = False) -> None:
        self._sent: list[RecordedWhatsAppOutbound] = []
        self._fail_remaining = fail_next_attempts
        self._always_fail = always_fail

    @property
    def sent_messages(self) -> tuple[RecordedWhatsAppOutbound, ...]:
        """Return immutable snapshot of recorded mock deliveries."""
        return tuple(self._sent)

    async def send_text(
        self,
        *,
        to_wa_id: str,
        text: str,
    ) -> WhatsAppSendResult:
        """Record a mock text message send or raise configured simulated errors."""
        if self._always_fail or self._fail_remaining > 0:
            if self._fail_remaining > 0:
                self._fail_remaining -= 1
            raise WhatsAppRateLimitError(retry_after_seconds=0.0)
        msg_id = f"wamid.mock.{uuid4().hex[:16]}"
        self._sent.append(
            RecordedWhatsAppOutbound(
                kind="text",
                to_wa_id=to_wa_id,
                text=text,
                template_name=None,
                language_code=None,
                body_parameters=(),
                provider_message_id=msg_id,
            )
        )
        return WhatsAppSendResult(provider_message_id=msg_id, accepted=True, status_code=200)

    async def send_template(
        self,
        *,
        to_wa_id: str,
        template_name: str,
        language_code: str,
        body_parameters: tuple[str, ...],
    ) -> WhatsAppSendResult:
        """Record a mock approved template message send."""
        if self._always_fail or self._fail_remaining > 0:
            if self._fail_remaining > 0:
                self._fail_remaining -= 1
            raise WhatsAppTransportError(
                "Simulated WhatsApp Cloud API outage.",
                error_code="whatsapp_provider_5xx",
                status_code=503,
                retryable=True,
            )
        msg_id = f"wamid.tmpl.{uuid4().hex[:16]}"
        self._sent.append(
            RecordedWhatsAppOutbound(
                kind="template",
                to_wa_id=to_wa_id,
                text=None,
                template_name=template_name,
                language_code=language_code,
                body_parameters=body_parameters,
                provider_message_id=msg_id,
            )
        )
        return WhatsAppSendResult(provider_message_id=msg_id, accepted=True, status_code=200)


class HttpxWhatsAppTransport:
    """Official Meta WhatsApp Business Cloud API transport with retry and secret hygiene."""

    def __init__(
        self,
        *,
        access_token: SecretStr | None,
        phone_number_id: str | None,
        api_version: str = "v21.0",
        base_url: str = "https://graph.facebook.com",
        timeout_seconds: float = 15.0,
        max_retries: int = 2,
    ) -> None:
        self._access_token = access_token
        self._phone_number_id = (phone_number_id or "").strip()
        self._api_version = api_version.strip()
        self._base_url = base_url.rstrip("/")
        self._timeout = timeout_seconds
        self._max_retries = max_retries

    async def send_text(
        self,
        *,
        to_wa_id: str,
        text: str,
    ) -> WhatsAppSendResult:
        """Post a Cloud API text message payload."""
        body: dict[str, Any] = {
            "messaging_product": "whatsapp",
            "recipient_type": "individual",
            "to": to_wa_id.strip(),
            "type": "text",
            "text": {"preview_url": False, "body": text},
        }
        return await self._post_with_retry(to_wa_id=to_wa_id, payload=body)

    async def send_template(
        self,
        *,
        to_wa_id: str,
        template_name: str,
        language_code: str,
        body_parameters: tuple[str, ...],
    ) -> WhatsAppSendResult:
        """Post a Cloud API approved template message payload."""
        components: list[dict[str, Any]] = []
        if body_parameters:
            components.append(
                {
                    "type": "body",
                    "parameters": [{"type": "text", "text": p} for p in body_parameters],
                }
            )
        body: dict[str, Any] = {
            "messaging_product": "whatsapp",
            "to": to_wa_id.strip(),
            "type": "template",
            "template": {
                "name": template_name,
                "language": {"code": language_code},
                "components": components,
            },
        }
        return await self._post_with_retry(to_wa_id=to_wa_id, payload=body)

    async def _post_with_retry(
        self,
        *,
        to_wa_id: str,
        payload: dict[str, Any],
    ) -> WhatsAppSendResult:
        if self._access_token is None or not self._access_token.get_secret_value().strip():
            raise WhatsAppTransportError(
                "WHATSAPP_ACCESS_TOKEN is not configured.",
                error_code="whatsapp_token_missing",
                retryable=False,
            )
        if not self._phone_number_id:
            raise WhatsAppTransportError(
                "WHATSAPP_PHONE_NUMBER_ID is not configured.",
                error_code="whatsapp_phone_id_missing",
                retryable=False,
            )

        url = f"{self._base_url}/{self._api_version}/{self._phone_number_id}/messages"
        headers = {
            "Authorization": f"Bearer {self._access_token.get_secret_value().strip()}",
            "Content-Type": "application/json",
        }
        masked_to = mask_phone(to_wa_id)

        attempt = 0
        while True:
            try:
                async with httpx.AsyncClient(timeout=self._timeout) as client:
                    response = await client.post(url, headers=headers, json=payload)
            except (httpx.TimeoutException, httpx.TransportError) as exc:
                if attempt < self._max_retries:
                    attempt += 1
                    await asyncio.sleep(min(0.25 * attempt, 1.0))
                    continue
                _wa_client_logger.warning(
                    "WhatsApp transport error",
                    extra={"context": {"to_masked": masked_to, "error_type": type(exc).__name__}},
                )
                raise WhatsAppTransportError(
                    "Unable to reach WhatsApp Cloud API.",
                    error_code="whatsapp_network_error",
                    retryable=True,
                ) from exc

            if response.status_code == 429:
                retry_after_raw = response.headers.get("Retry-After")
                retry_after = (
                    float(retry_after_raw)
                    if retry_after_raw and retry_after_raw.replace(".", "", 1).isdigit()
                    else 0.5
                )
                if attempt < self._max_retries:
                    attempt += 1
                    await asyncio.sleep(min(retry_after, 2.0))
                    continue
                raise WhatsAppRateLimitError(retry_after_seconds=retry_after)

            if response.status_code >= 500:
                if attempt < self._max_retries:
                    attempt += 1
                    await asyncio.sleep(min(0.25 * attempt, 1.0))
                    continue
                raise WhatsAppTransportError(
                    "WhatsApp Cloud API returned a server error.",
                    error_code="whatsapp_provider_5xx",
                    status_code=response.status_code,
                    retryable=True,
                )

            if response.status_code >= 400:
                raise WhatsAppTransportError(
                    "WhatsApp Cloud API rejected the outbound payload.",
                    error_code="whatsapp_provider_4xx",
                    status_code=response.status_code,
                    retryable=False,
                )

            parsed: dict[str, Any] = {}
            try:
                data = response.json()
                if isinstance(data, dict):
                    parsed = data
            except ValueError:
                parsed = {}

            messages = parsed.get("messages")
            msg_id = (
                str(messages[0]["id"])
                if isinstance(messages, list) and messages and isinstance(messages[0], dict)
                else f"wamid.accepted.{uuid4().hex[:12]}"
            )
            return WhatsAppSendResult(
                provider_message_id=msg_id,
                accepted=True,
                status_code=response.status_code,
                payload=parsed,
            )
