"""Separate development entry point for running Telegram long polling.

Run explicitly from backend/ as:
    python -m app.channels.telegram.polling

Never started automatically when the FastAPI application boots.
"""

from __future__ import annotations

import asyncio
import logging
import sys

from app.api.container import build_default_container
from app.core.config import get_settings
from app.core.errors import ServiceUnavailableError, ValidationAppError
from app.core.logging import APP_LOGGER_NAME, configure_logging


def main() -> int:
    """Validate Telegram and database configuration and start long polling."""
    settings = get_settings()
    configure_logging(level=settings.log_level, log_format=settings.log_format)
    logger = logging.getLogger(f"{APP_LOGGER_NAME}.telegram.polling")

    container = build_default_container(settings)
    try:
        container.telegram_adapter.require_bot_token()
        if container.database_manager is not None:
            container.database_manager.initialize()
    except (ValidationAppError, ServiceUnavailableError) as exc:
        logger.error(exc.message)
        print(f"Configuration error: {exc.message}", file=sys.stderr)
        return 1

    logger.info(
        "Starting Telegram bot long polling",
        extra={"context": {"persistence_backend": settings.resolved_persistence_backend}},
    )
    try:
        container.telegram_adapter.run_polling()
    finally:
        asyncio.run(container.aclose())
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
