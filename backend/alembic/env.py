"""Async Alembic environment configuration."""

from __future__ import annotations

import asyncio
from logging.config import fileConfig

from sqlalchemy import pool
from sqlalchemy.engine import Connection
from sqlalchemy.ext.asyncio import async_engine_from_config

from alembic import context
from app.core.config import get_settings
from app.database.tables import metadata
from app.database.url import build_asyncpg_engine_config

config = context.config

if config.config_file_name is not None:
    fileConfig(config.config_file_name, disable_existing_loggers=False)

target_metadata = metadata


def _resolve_dsn_and_connect_args() -> tuple[str, dict[str, object]]:
    configured = config.get_main_option("sqlalchemy.url")
    if configured:
        return build_asyncpg_engine_config(configured)

    settings = get_settings()
    if settings.database_url is None or not settings.is_database_configured:
        raise RuntimeError(
            "DATABASE_URL must be configured (via environment, .env, or alembic config) "
            "to run database migrations."
        )
    return build_asyncpg_engine_config(
        settings.database_url.get_secret_value(),
        ssl_mode=settings.database_ssl_mode,
        connect_timeout=settings.database_connect_timeout,
    )


def run_migrations_offline() -> None:
    """Run migrations in 'offline' mode."""
    url, _ = _resolve_dsn_and_connect_args()
    context.configure(
        url=url,
        target_metadata=target_metadata,
        literal_binds=True,
        dialect_opts={"paramstyle": "named"},
        compare_type=True,
    )
    with context.begin_transaction():
        context.run_migrations()


def _do_run_migrations(connection: Connection) -> None:
    context.configure(
        connection=connection,
        target_metadata=target_metadata,
        compare_type=True,
    )
    with context.begin_transaction():
        context.run_migrations()


async def run_async_migrations() -> None:
    """Run migrations online using asyncpg engine."""
    dsn, connect_args = _resolve_dsn_and_connect_args()
    section = config.get_section(config.config_ini_section, {})
    section["sqlalchemy.url"] = dsn

    connectable = async_engine_from_config(
        section,
        prefix="sqlalchemy.",
        poolclass=pool.NullPool,
        connect_args=connect_args,
    )
    async with connectable.connect() as connection:
        await connection.run_sync(_do_run_migrations)
    await connectable.dispose()


def run_migrations_online() -> None:
    """Run migrations in 'online' mode."""
    connectable = config.attributes.get("connection")
    if connectable is not None:
        _do_run_migrations(connectable)
        return
    asyncio.run(run_async_migrations())


if context.is_offline_mode():
    run_migrations_offline()
else:
    run_migrations_online()
