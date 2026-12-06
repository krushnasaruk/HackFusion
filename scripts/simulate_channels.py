"""Local Telegram and WhatsApp channel simulation CLI sharing UnifiedChannelIntakeService.

Demonstrates end-to-end simulated Telegram and WhatsApp grievance intake,
multilingual handling, AI triage, deterministic policy evaluation, and
PostgreSQL/in-memory persistence without requiring external API tokens.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import sys
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from pydantic import SecretStr

REPO_ROOT = Path(__file__).resolve().parents[1]
BACKEND_DIR = REPO_ROOT / "backend"
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

from app.api.container import build_default_container  # noqa: E402
from app.channels.base import NormalizedChannelMessage, NormalizedMessageKind  # noqa: E402
from app.channels.telegram.handlers import (  # noqa: E402
    IncomingTelegramEvent,
    IncomingTelegramEventType,
)
from app.core.config import Settings  # noqa: E402
from app.models.enums import Channel  # noqa: E402


async def run_channel_simulation(*, persistence_backend: str = "memory") -> dict[str, Any]:
    """Execute simulated Telegram and WhatsApp grievance intake flows."""
    settings = Settings.for_testing(
        persistence_backend=persistence_backend,
        auth_signing_secret=SecretStr("local-simulation-signing-secret-min-32-chars!!"),
        ai_provider="mock",
        embedding_provider="mock",
        whatsapp_provider="mock",
    )
    container = build_default_container(settings)
    if container.database_manager is not None:
        container.database_manager.initialize()

    try:
        if container.telegram_handler is None or container.whatsapp_handler is None:
            raise RuntimeError("Channel handlers failed to initialize.")

        # 1. Telegram guided workflow (start -> EN -> text -> category -> loc -> urg -> confirm)
        tg_user = "sim-tg-9001"
        tg_steps = [
            IncomingTelegramEvent(
                user_key=tg_user,
                chat_id=tg_user,
                event_type=IncomingTelegramEventType.COMMAND,
                command="start",
            ),
            IncomingTelegramEvent(
                user_key=tg_user,
                chat_id=tg_user,
                event_type=IncomingTelegramEventType.CALLBACK,
                callback_data="lang:en",
            ),
            IncomingTelegramEvent(
                user_key=tg_user,
                chat_id=tg_user,
                event_type=IncomingTelegramEventType.TEXT,
                text=("Severe water leakage in Hostel Block B dining hall corridor since morning."),
            ),
            IncomingTelegramEvent(
                user_key=tg_user,
                chat_id=tg_user,
                event_type=IncomingTelegramEventType.CALLBACK,
                callback_data="cat:hostel_dining",
            ),
            IncomingTelegramEvent(
                user_key=tg_user,
                chat_id=tg_user,
                event_type=IncomingTelegramEventType.TEXT,
                text="Hostel Block B Dining Hall",
            ),
            IncomingTelegramEvent(
                user_key=tg_user,
                chat_id=tg_user,
                event_type=IncomingTelegramEventType.CALLBACK,
                callback_data="urg:high",
            ),
            IncomingTelegramEvent(
                user_key=tg_user,
                chat_id=tg_user,
                event_type=IncomingTelegramEventType.CALLBACK,
                callback_data="action:confirm",
            ),
        ]
        tg_confirm = ()
        for evt in tg_steps:
            tg_confirm = await container.telegram_handler.handle_event(evt)

        # 2. WhatsApp Hindi workflow (start -> hi -> text -> cat -> loc -> urg -> confirm)
        wa_user = "919988776655"
        now = datetime.now(tz=UTC)
        wa_steps = [
            NormalizedChannelMessage(
                channel=Channel.WHATSAPP,
                channel_user_ref=wa_user,
                external_message_id="sim-wa-1",
                conversation_reference=wa_user,
                event_kind=NormalizedMessageKind.COMMAND,
                original_message="/start",
                command="start",
                submission_timestamp=now,
            ),
            NormalizedChannelMessage(
                channel=Channel.WHATSAPP,
                channel_user_ref=wa_user,
                external_message_id="sim-wa-2",
                conversation_reference=wa_user,
                event_kind=NormalizedMessageKind.TEXT,
                original_message="2",
                submission_timestamp=now,
            ),
            NormalizedChannelMessage(
                channel=Channel.WHATSAPP,
                channel_user_ref=wa_user,
                external_message_id="sim-wa-3",
                conversation_reference=wa_user,
                event_kind=NormalizedMessageKind.TEXT,
                original_message="वार्ड 5 में सड़क के किनारे कचरा दो दिनों से नहीं उठाया गया है।",
                submission_timestamp=now,
            ),
            NormalizedChannelMessage(
                channel=Channel.WHATSAPP,
                channel_user_ref=wa_user,
                external_message_id="sim-wa-4",
                conversation_reference=wa_user,
                event_kind=NormalizedMessageKind.TEXT,
                original_message="2",
                submission_timestamp=now,
            ),
            NormalizedChannelMessage(
                channel=Channel.WHATSAPP,
                channel_user_ref=wa_user,
                external_message_id="sim-wa-5",
                conversation_reference=wa_user,
                event_kind=NormalizedMessageKind.TEXT,
                original_message="वार्ड 5 मुख्य मार्ग",
                submission_timestamp=now,
            ),
            NormalizedChannelMessage(
                channel=Channel.WHATSAPP,
                channel_user_ref=wa_user,
                external_message_id="sim-wa-6",
                conversation_reference=wa_user,
                event_kind=NormalizedMessageKind.TEXT,
                original_message="3",
                submission_timestamp=now,
            ),
            NormalizedChannelMessage(
                channel=Channel.WHATSAPP,
                channel_user_ref=wa_user,
                external_message_id="sim-wa-7",
                conversation_reference=wa_user,
                event_kind=NormalizedMessageKind.TEXT,
                original_message="CONFIRM",
                submission_timestamp=now,
            ),
        ]
        wa_confirm = ()
        for msg in wa_steps:
            wa_confirm = await container.whatsapp_handler.handle_message(msg)

        tg_complaints = await container.complaint_service.list_for_channel_user(
            originating_channel=Channel.TELEGRAM,
            channel_user_ref=tg_user,
        )
        wa_complaints = await container.complaint_service.list_for_channel_user(
            originating_channel=Channel.WHATSAPP,
            channel_user_ref=wa_user,
        )
        return {
            "telegram_replies": [a.text for a in tg_confirm],
            "telegram_complaints": [c.complaint_id for c in tg_complaints],
            "whatsapp_replies": [a.text for a in wa_confirm],
            "whatsapp_complaints": [c.complaint_id for c in wa_complaints],
        }
    finally:
        await container.aclose()


def main() -> int:
    parser = argparse.ArgumentParser(description="Simulate Telegram and WhatsApp intake flows.")
    parser.add_argument(
        "--backend",
        choices=("memory", "postgres"),
        default="memory",
        help="Persistence backend for simulation (default: memory).",
    )
    args = parser.parse_args()
    summary = asyncio.run(run_channel_simulation(persistence_backend=args.backend))
    print(json.dumps(summary, indent=2, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
