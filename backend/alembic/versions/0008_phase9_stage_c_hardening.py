"""Phase 9 Stage C database hardening: TRUNCATE immutability, constraint names, retry scheduling.

Revision ID: 0008_phase9_stage_c
Revises: 0007_phase9_security
Create Date: 2026-12-06 08:30:00+00:00
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "0008_phase9_stage_c"
down_revision: str | Sequence[str] | None = "0007_phase9_security"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    """Enforce BEFORE TRUNCATE immutability, normalize 0004 constraints, and add retry schedule."""
    op.execute(
        """
        CREATE TRIGGER trg_audit_logs_no_truncate
        BEFORE TRUNCATE ON audit_logs
        FOR EACH STATEMENT
        EXECUTE FUNCTION prevent_audit_log_mutation();
        """
    )
    op.execute(
        """
        CREATE TRIGGER trg_policy_decisions_no_truncate
        BEFORE TRUNCATE ON policy_decisions
        FOR EACH STATEMENT
        EXECUTE FUNCTION prevent_policy_decision_mutation();
        """
    )

    op.execute(
        """
        DO $$
        DECLARE
            rec RECORD;
            new_name TEXT;
        BEGIN
            FOR rec IN
                SELECT con.conrelid, con.conname, cls.relname AS tbl_name
                FROM pg_constraint con
                JOIN pg_class cls ON cls.oid = con.conrelid
                JOIN pg_namespace nsp ON nsp.oid = cls.relnamespace
                WHERE nsp.nspname = current_schema()
                  AND con.contype = 'c'
                  AND con.conname LIKE ('ck_' || cls.relname || '_ck_%')
            LOOP
                new_name := substr(rec.conname, length('ck_' || rec.tbl_name || '_') + 1);
                IF length(new_name) > 0 AND length(new_name) <= 63 AND NOT EXISTS (
                    SELECT 1 FROM pg_constraint c2
                    WHERE c2.conrelid = rec.conrelid AND c2.conname = new_name
                ) THEN
                    EXECUTE format(
                        'ALTER TABLE %I RENAME CONSTRAINT %I TO %I',
                        rec.tbl_name,
                        rec.conname,
                        new_name
                    );
                END IF;
            END LOOP;
        END $$;
        """
    )

    op.add_column(
        "notifications",
        sa.Column("next_retry_at", sa.DateTime(timezone=True), nullable=True),
    )
    op.create_index(
        "ix_notifications_retry_due",
        "notifications",
        ["delivery_status", "next_retry_at"],
    )


def downgrade() -> None:
    """Revert Stage C hardening migration cleanly."""
    op.drop_index("ix_notifications_retry_due", table_name="notifications")
    op.drop_column("notifications", "next_retry_at")
    op.execute("DROP TRIGGER IF EXISTS trg_policy_decisions_no_truncate ON policy_decisions;")
    op.execute("DROP TRIGGER IF EXISTS trg_audit_logs_no_truncate ON audit_logs;")
