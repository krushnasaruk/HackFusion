"""PostgreSQL advisory lock verification tests (Phase 3 lock safety audit)."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator, Iterator
from datetime import UTC, datetime
from pathlib import Path

import pytest
from alembic.config import Config
from pgserver.postgres_server import get_server
from sqlalchemy import text
from sqlalchemy.ext.asyncio import create_async_engine

from alembic import command
from app.channels.telegram.conversation import ConversationSession, ConversationState
from app.core.config import Settings
from app.core.errors import ValidationAppError
from app.database.engine import DatabaseManager
from app.database.url import build_asyncpg_engine_config
from app.infrastructure.postgres_repositories import PostgreSQLConversationStore
from app.models.enums import Language

pytestmark = pytest.mark.integration

BACKEND_DIR = Path(__file__).resolve().parents[2]


@pytest.fixture(scope="module")
def pg_lock_uri(tmp_path_factory: pytest.TempPathFactory) -> Iterator[str]:
    """Start an isolated migrated PostgreSQL cluster for advisory lock tests."""
    data_dir = tmp_path_factory.mktemp("pg_lock_verify")
    server = get_server(str(data_dir))
    uri = server.get_uri()
    cfg = Config(str(BACKEND_DIR / "alembic.ini"))
    cfg.set_main_option("script_location", str(BACKEND_DIR / "alembic"))
    cfg.set_main_option("sqlalchemy.url", uri)
    command.upgrade(cfg, "head")
    try:
        yield uri
    finally:
        server.cleanup()


@pytest.fixture
async def pg_single_conn_settings(pg_lock_uri: str) -> AsyncIterator[Settings]:
    """Settings configured with pool_size=1, max_overflow=0 to prove pool reuse."""
    settings = Settings.for_testing(
        database_url=pg_lock_uri,
        persistence_backend="postgres",
        database_pool_size=1,
        database_max_overflow=0,
        database_connect_timeout=5.0,
    )
    yield settings
    dsn, args = build_asyncpg_engine_config(pg_lock_uri)
    engine = create_async_engine(dsn, connect_args=args)
    try:
        async with engine.begin() as conn:
            await conn.execute(text("TRUNCATE TABLE conversation_sessions CASCADE"))
    finally:
        await engine.dispose()


async def _count_advisory_locks_for_key(db: DatabaseManager, lock_key: int) -> int:
    key_hi = (lock_key >> 32) & 0xFFFFFFFF
    key_lo = lock_key & 0xFFFFFFFF
    # Postgres stores signed int32 in pg_locks classid/objid.
    signed_hi = key_hi - 0x100000000 if key_hi >= 0x80000000 else key_hi
    signed_lo = key_lo - 0x100000000 if key_lo >= 0x80000000 else key_lo
    async with db.session_scope() as (session, _):
        count = (
            await session.execute(
                text(
                    "SELECT COUNT(*) FROM pg_locks "
                    "WHERE locktype = 'advisory' "
                    "AND ((classid = :hi AND objid = :lo) OR objid = :lo)"
                ),
                {"hi": signed_hi, "lo": signed_lo},
            )
        ).scalar_one()
        return int(count)


async def test_xact_advisory_lock_releases_on_normal_exception_and_cancellation_and_reuses_pool(
    pg_single_conn_settings: Settings,
) -> None:
    """Verify pg_advisory_xact_lock never leaks across pool connections on any exit path."""
    db_holder = DatabaseManager(pg_single_conn_settings)
    db_observer = DatabaseManager(pg_single_conn_settings)
    db_holder.initialize()
    db_observer.initialize()
    lock_key = 987654321098765
    try:
        # 1. Normal completion: lock is visible while inside block, released upon commit.
        async with (
            db_holder.advisory_lock(lock_key),
            db_observer.session_scope() as (
                obs_session,
                _,
            ),
        ):
            acquired = (
                await obs_session.execute(
                    text("SELECT pg_try_advisory_xact_lock(:k)"),
                    {"k": lock_key},
                )
            ).scalar_one()
            assert acquired is False
        assert await _count_advisory_locks_for_key(db_observer, lock_key) == 0

        # 2. Exception exit: rollback releases lock and reuses single pool slot cleanly.
        with pytest.raises(ValidationAppError, match="boom"):
            async with db_holder.advisory_lock(lock_key):
                raise ValidationAppError("boom", code="test_boom")

        assert await _count_advisory_locks_for_key(db_observer, lock_key) == 0
        async with db_holder.advisory_lock(lock_key):
            pass
        assert await _count_advisory_locks_for_key(db_observer, lock_key) == 0

        # 3. asyncio.CancelledError exit: rollback releases lock and reuses exact pooled connection.
        entered = asyncio.Event()

        async def _cancel_victim() -> None:
            async with db_holder.advisory_lock(lock_key):
                entered.set()
                await asyncio.sleep(30)

        task = asyncio.create_task(_cancel_victim())
        await entered.wait()
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task

        assert await _count_advisory_locks_for_key(db_observer, lock_key) == 0
        # Verify db_holder's 1-slot pool was NOT poisoned or leaked.
        async with db_holder.session_scope() as (reused_session, _):
            assert (await reused_session.execute(text("SELECT 1"))).scalar_one() == 1
    finally:
        await db_holder.dispose()
        await db_observer.dispose()


async def test_cross_manager_conversation_lock_serializes_concurrent_stores(
    pg_lock_uri: str,
) -> None:
    """Verify separate managers/stores serialize via Postgres advisory lock cleanly."""
    settings = Settings.for_testing(
        database_url=pg_lock_uri,
        persistence_backend="postgres",
        database_pool_size=2,
        database_max_overflow=0,
    )
    db_proc_a = DatabaseManager(settings)
    db_proc_b = DatabaseManager(settings)
    db_proc_a.initialize()
    db_proc_b.initialize()

    store_a = PostgreSQLConversationStore(db_proc_a, ttl_seconds=600)
    store_b = PostgreSQLConversationStore(db_proc_b, ttl_seconds=600)
    now = datetime(2026, 12, 3, 12, 0, 0, tzinfo=UTC)

    try:
        # Seed initial session
        async with store_a.user_lock("lock-user-1"):
            await store_a.save(
                ConversationSession(
                    user_key="lock-user-1",
                    state=ConversationState.LANGUAGE_SELECTION,
                    submission_idempotency_key="lock-idem-1",
                    created_at=now,
                    updated_at=now,
                )
            )

        events: list[str] = []
        a_inside = asyncio.Event()

        async def _worker_a() -> None:
            async with store_a.user_lock("lock-user-1"):
                events.append("a_enter")
                a_inside.set()
                await asyncio.sleep(0.15)
                sess = await store_a.get("lock-user-1")
                assert sess is not None
                await store_a.save(
                    sess.model_copy(
                        update={
                            "state": ConversationState.DESCRIPTION,
                            "language": Language.EN,
                            "updated_at": now,
                        }
                    )
                )
                events.append("a_exit")

        async def _worker_b() -> None:
            await a_inside.wait()
            async with store_b.user_lock("lock-user-1"):
                events.append("b_enter")
                sess = await store_b.get("lock-user-1")
                assert sess is not None
                # Must see worker_a's committed state after lock handoff!
                assert sess.state == ConversationState.DESCRIPTION
                assert sess.language == Language.EN
                events.append("b_exit")

        await asyncio.gather(_worker_a(), _worker_b())
        assert events == ["a_enter", "a_exit", "b_enter", "b_exit"]

        # Verify rollback inside user_lock does NOT persist uncommitted intermediate save.
        with pytest.raises(ValidationAppError, match="abort_after_save"):
            async with store_a.user_lock("lock-user-1"):
                sess = await store_a.get("lock-user-1")
                assert sess is not None
                await store_a.save(sess.model_copy(update={"state": ConversationState.CATEGORY}))
                raise ValidationAppError("abort_after_save", code="abort_test")

        reloaded = await store_b.get("lock-user-1")
        assert reloaded is not None
        assert reloaded.state == ConversationState.DESCRIPTION
    finally:
        await db_proc_a.dispose()
        await db_proc_b.dispose()
