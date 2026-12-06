"""Phase 9 security hardening migration: challenges, heartbeats, and ID constraints.

Revision ID: 0007_phase9_security
Revises: 0006_phase8_multichannel_ops
Create Date: 2026-12-04 00:32:00+00:00
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from alembic import op

revision: str = "0007_phase9_security"
down_revision: str | Sequence[str] | None = "0006_phase8_multichannel_ops"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    """Add citizen challenge verification, worker heartbeat tracking, and ID format constraint."""
    op.create_table(
        "citizen_verification_challenges",
        sa.Column("challenge_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("complaint_id", sa.String(length=16), nullable=False),
        sa.Column("originating_channel", sa.String(length=32), nullable=False),
        sa.Column("channel_user_ref", sa.String(length=128), nullable=False),
        sa.Column("code_hash", sa.String(length=128), nullable=False),
        sa.Column(
            "attempt_count",
            sa.Integer(),
            server_default=sa.text("0"),
            nullable=False,
        ),
        sa.Column(
            "max_attempts",
            sa.Integer(),
            server_default=sa.text("5"),
            nullable=False,
        ),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("consumed_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("invalidated_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.CheckConstraint(
            "originating_channel IN ('telegram', 'whatsapp', 'web', 'api')",
            name="valid_channel",
        ),
        sa.CheckConstraint("char_length(btrim(channel_user_ref)) > 0", name="user_ref_nonempty"),
        sa.CheckConstraint("char_length(btrim(code_hash)) >= 32", name="code_hash_len"),
        sa.CheckConstraint("attempt_count >= 0", name="attempt_nonneg"),
        sa.CheckConstraint("max_attempts >= 1", name="max_attempts_pos"),
        sa.ForeignKeyConstraint(
            ["complaint_id"],
            ["complaints.complaint_id"],
            name="fk_citizen_challenges_complaint_id",
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("challenge_id", name="pk_citizen_verification_challenges"),
    )
    op.create_index(
        "ix_citizen_challenges_lookup",
        "citizen_verification_challenges",
        ["complaint_id", "originating_channel", "channel_user_ref", sa.text("created_at DESC")],
    )

    op.create_table(
        "worker_heartbeats",
        sa.Column("worker_name", sa.String(length=64), nullable=False),
        sa.Column("status", sa.String(length=32), nullable=False),
        sa.Column("last_heartbeat", sa.DateTime(timezone=True), nullable=False),
        sa.Column(
            "iterations",
            sa.Integer(),
            server_default=sa.text("0"),
            nullable=False,
        ),
        sa.Column(
            "notifications_retried",
            sa.Integer(),
            server_default=sa.text("0"),
            nullable=False,
        ),
        sa.Column(
            "recommendations_refreshed",
            sa.Integer(),
            server_default=sa.text("0"),
            nullable=False,
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.CheckConstraint("char_length(btrim(worker_name)) > 0", name="worker_name_nonempty"),
        sa.CheckConstraint("iterations >= 0", name="iterations_nonneg"),
        sa.PrimaryKeyConstraint("worker_name", name="pk_worker_heartbeats"),
    )

    op.create_check_constraint(
        "valid_id_format",
        "complaints",
        "complaint_id ~ '^HF-[0-9]{4}-[23456789ABCDEFGHJKMNPQRSTUVWXYZ]{8}$'",
    )


def downgrade() -> None:
    """Revert Phase 9 security tables and complaint ID regex constraint."""
    op.drop_constraint("valid_id_format", "complaints", type_="check")
    op.drop_table("worker_heartbeats")
    op.drop_index("ix_citizen_challenges_lookup", table_name="citizen_verification_challenges")
    op.drop_table("citizen_verification_challenges")
