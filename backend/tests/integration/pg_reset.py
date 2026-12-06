"""Test-only fixture reset helpers respecting immutable PostgreSQL triggers during runtime."""

from __future__ import annotations

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncConnection


async def reset_tables_for_test(conn: AsyncConnection, truncate_sql: str) -> None:
    """Temporarily bypass append-only TRUNCATE triggers solely inside pytest fixture teardown."""
    await conn.execute(text("ALTER TABLE audit_logs DISABLE TRIGGER trg_audit_logs_no_truncate"))
    await conn.execute(
        text("ALTER TABLE policy_decisions DISABLE TRIGGER trg_policy_decisions_no_truncate")
    )
    try:
        await conn.execute(text(truncate_sql))
    finally:
        await conn.execute(text("ALTER TABLE audit_logs ENABLE TRIGGER trg_audit_logs_no_truncate"))
        await conn.execute(
            text("ALTER TABLE policy_decisions ENABLE TRIGGER trg_policy_decisions_no_truncate")
        )
