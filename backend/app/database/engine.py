"""Async PostgreSQL engine, connection pool lifecycle, transaction scope, and readiness."""

from __future__ import annotations

import logging
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager
from contextvars import ContextVar
from typing import Protocol

import asyncpg  # type: ignore[import-untyped]
from sqlalchemy import text
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import (
    AsyncEngine,
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)

from app.core.config import Settings
from app.core.errors import ServiceUnavailableError
from app.core.logging import APP_LOGGER_NAME
from app.database.url import build_asyncpg_engine_config
from app.interfaces.database import DatabaseHealthResult
from app.models.enums import HealthStatus

_db_logger = logging.getLogger(f"{APP_LOGGER_NAME}.database")


class TransactionManager(Protocol):
    """Protocol providing atomic transaction boundaries across repositories."""

    @asynccontextmanager
    def transaction(self) -> AsyncIterator[None]:
        """Execute wrapped operations atomically, rolling back on error."""
        ...

    def after_commit(self, callback: Callable[[], Awaitable[None]]) -> None:
        """Schedule an async callback to execute strictly after outermost transaction commit."""
        ...


class NoOpTransactionManager:
    """No-op transaction manager for explicit in-memory mode."""

    def __init__(self) -> None:
        self._after_commit_frames: ContextVar[list[list[Callable[[], Awaitable[None]]]] | None] = (
            ContextVar("noop_after_commit_frames", default=None)
        )

    def after_commit(self, callback: Callable[[], Awaitable[None]]) -> None:
        frames = self._after_commit_frames.get()
        if frames:
            frames[-1].append(callback)

    @asynccontextmanager
    async def transaction(self) -> AsyncIterator[None]:
        """Yield without creating a database transaction while honoring after_commit hooks."""
        existing_frames = self._after_commit_frames.get()
        if existing_frames is not None:
            existing_frames.append([])
            committed = False
            try:
                yield
                committed = True
            finally:
                frame = existing_frames.pop()
                if committed and existing_frames:
                    existing_frames[-1].extend(frame)
            return

        new_frames: list[list[Callable[[], Awaitable[None]]]] = [[]]
        token = self._after_commit_frames.set(new_frames)
        callbacks: list[Callable[[], Awaitable[None]]] = []
        try:
            yield
            callbacks = new_frames[0]
        finally:
            self._after_commit_frames.reset(token)
        for cb in callbacks:
            await cb()


class DatabaseManager:
    """Lazy-connecting, lifespan-managed async PostgreSQL engine and session manager."""

    def __init__(self, settings: Settings) -> None:
        self._settings = settings
        self._engine: AsyncEngine | None = None
        self._session_factory: async_sessionmaker[AsyncSession] | None = None
        self._active_session: ContextVar[AsyncSession | None] = ContextVar(
            "active_db_session",
            default=None,
        )
        self._after_commit_frames: ContextVar[list[list[Callable[[], Awaitable[None]]]] | None] = (
            ContextVar("db_after_commit_frames", default=None)
        )

    def after_commit(self, callback: Callable[[], Awaitable[None]]) -> None:
        """Register callback to run strictly after the outermost PostgreSQL commit."""
        frames = self._after_commit_frames.get()
        if frames:
            frames[-1].append(callback)

    @property
    def is_initialized(self) -> bool:
        """Return True when the async engine pool has been constructed."""
        return self._engine is not None and self._session_factory is not None

    def initialize(self) -> None:
        """Create the shared async engine pool without blocking on startup network calls."""
        if self._engine is not None and self._session_factory is not None:
            return
        if not self._settings.is_database_configured or self._settings.database_url is None:
            raise ServiceUnavailableError(
                "PostgreSQL persistence is active, but DATABASE_URL is not configured.",
                code="database_not_configured",
            )

        dsn, connect_args = build_asyncpg_engine_config(
            self._settings.database_url.get_secret_value(),
            ssl_mode=self._settings.database_ssl_mode,
            connect_timeout=self._settings.database_connect_timeout,
            require_tls=self._settings.is_production,
        )
        self._engine = create_async_engine(
            dsn,
            pool_size=self._settings.database_pool_size,
            max_overflow=self._settings.database_max_overflow,
            pool_timeout=self._settings.database_connect_timeout,
            pool_pre_ping=True,
            pool_recycle=1800,
            connect_args=connect_args,
        )
        self._session_factory = async_sessionmaker(
            self._engine,
            expire_on_commit=False,
            class_=AsyncSession,
        )

    async def dispose(self) -> None:
        """Close all pooled database connections during application shutdown."""
        if self._engine is not None:
            await self._engine.dispose()
        self._engine = None
        self._session_factory = None

    def _require_factory(self) -> tuple[AsyncEngine, async_sessionmaker[AsyncSession]]:
        if self._engine is None or self._session_factory is None:
            self.initialize()
        if self._engine is None or self._session_factory is None:
            raise ServiceUnavailableError(
                "Database engine failed to initialize.",
                code="database_unavailable",
            )
        return self._engine, self._session_factory

    @asynccontextmanager
    async def transaction(self) -> AsyncIterator[None]:
        """Run multiple repository operations within one atomic PostgreSQL transaction."""
        ambient = self._active_session.get()
        if ambient is not None:
            frames = self._after_commit_frames.get()
            if frames is not None:
                frames.append([])
            committed = False
            try:
                async with ambient.begin_nested():
                    yield
                committed = True
            finally:
                if frames is not None and len(frames) > 1:
                    savepoint_cbs = frames.pop()
                    if committed:
                        frames[-1].extend(savepoint_cbs)
            return

        _, factory = self._require_factory()
        new_frames: list[list[Callable[[], Awaitable[None]]]] = [[]]
        callbacks: list[Callable[[], Awaitable[None]]] = []
        frames_token = self._after_commit_frames.set(new_frames)
        try:
            async with factory() as session, session.begin():
                token = self._active_session.set(session)
                try:
                    yield
                finally:
                    self._active_session.reset(token)
            callbacks = new_frames[0]
        except ServiceUnavailableError:
            raise
        except (
            SQLAlchemyError,
            asyncpg.PostgresError,
            asyncpg.InterfaceError,
            OSError,
            TimeoutError,
        ) as exc:
            _db_logger.error(
                "Database transaction failed",
                extra={"context": {"error_type": type(exc).__name__}},
            )
            raise ServiceUnavailableError(
                "Database service is temporarily unavailable.",
                code="database_unavailable",
            ) from exc
        finally:
            self._after_commit_frames.reset(frames_token)
        for cb in callbacks:
            await cb()

    @asynccontextmanager
    async def session_scope(self) -> AsyncIterator[tuple[AsyncSession, bool]]:
        """Yield (session, owns_transaction) participating in ambient transaction if present."""
        ambient = self._active_session.get()
        if ambient is not None:
            yield ambient, False
            return

        _, factory = self._require_factory()
        try:
            async with factory() as session, session.begin():
                yield session, True
        except ServiceUnavailableError:
            raise
        except (
            SQLAlchemyError,
            asyncpg.PostgresError,
            asyncpg.InterfaceError,
            OSError,
            TimeoutError,
        ) as exc:
            _db_logger.error(
                "Database session failed",
                extra={"context": {"error_type": type(exc).__name__}},
            )
            raise ServiceUnavailableError(
                "Database service is temporarily unavailable.",
                code="database_unavailable",
            ) from exc

    @asynccontextmanager
    async def advisory_lock(self, lock_key: int) -> AsyncIterator[None]:
        """Acquire a transaction-scoped PostgreSQL advisory lock (pg_advisory_xact_lock).

        Transaction-scoped locks bind to the enclosing transaction and are released
        automatically by PostgreSQL on COMMIT or ROLLBACK (including exceptions,
        task cancellation, or disconnects), preventing pooled connection lock leaks.
        """
        ambient = self._active_session.get()
        if ambient is not None:
            await self._acquire_xact_lock(ambient, lock_key)
            yield
            return

        async with self.transaction():
            session = self._active_session.get()
            if session is None:  # pragma: no cover - guarded by self.transaction()
                raise ServiceUnavailableError(
                    "Database transaction failed to initialize.",
                    code="database_unavailable",
                )
            await self._acquire_xact_lock(session, lock_key)
            yield

    async def _acquire_xact_lock(self, session: AsyncSession, lock_key: int) -> None:
        try:
            await session.execute(
                text("SELECT pg_advisory_xact_lock(:lock_key)"),
                {"lock_key": lock_key},
            )
        except (SQLAlchemyError, OSError, TimeoutError) as exc:
            _db_logger.error(
                "Database advisory lock acquisition failed",
                extra={"context": {"error_type": type(exc).__name__}},
            )
            raise ServiceUnavailableError(
                "Database service is temporarily unavailable.",
                code="database_unavailable",
            ) from exc

    async def ping(self) -> None:
        """Verify live PostgreSQL connectivity via SELECT 1."""
        engine, _ = self._require_factory()
        try:
            async with engine.connect() as conn:
                await conn.execute(text("SELECT 1"))
        except (SQLAlchemyError, OSError, TimeoutError) as exc:
            _db_logger.warning(
                "PostgreSQL health probe failed",
                extra={"context": {"error_type": type(exc).__name__}},
            )
            raise ServiceUnavailableError(
                "Database health probe failed.",
                code="database_unavailable",
            ) from exc


class PostgreSQLDatabaseProbe:
    """Real readiness probe verifying PostgreSQL connectivity."""

    def __init__(self, db_manager: DatabaseManager) -> None:
        self._db_manager = db_manager

    async def check_health(self) -> DatabaseHealthResult:
        """Run SELECT 1 against PostgreSQL and return sanitized readiness status."""
        try:
            await self._db_manager.ping()
        except ServiceUnavailableError:
            return DatabaseHealthResult(
                status=HealthStatus.UNHEALTHY,
                backend="postgresql",
                detail="Database connectivity check failed.",
            )
        return DatabaseHealthResult(
            status=HealthStatus.OK,
            backend="postgresql",
            detail="PostgreSQL database is reachable.",
        )


class InMemoryDatabaseProbe:
    """Readiness probe when explicit in-memory persistence is active."""

    async def check_health(self) -> DatabaseHealthResult:
        """Report healthy status for explicit non-production in-memory mode."""
        return DatabaseHealthResult(
            status=HealthStatus.OK,
            backend="memory",
            detail="Explicit in-memory persistence adapter active.",
        )
