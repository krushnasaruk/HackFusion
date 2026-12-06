"""Additive migration creating ai_execution_traces for AI Observatory telemetry.

Revision ID: 0009_ai_observability_traces
Revises: 0008_phase9_stage_c
Create Date: 2026-12-06 21:25:00+00:00
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from alembic import op

revision: str = "0009_ai_observability_traces"
down_revision: str | Sequence[str] | None = "0008_phase9_stage_c"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    """Add ai_execution_traces table and lookup indexes."""
    op.create_table(
        "ai_execution_traces",
        sa.Column("event_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("execution_id", sa.String(length=64), nullable=False),
        sa.Column("correlation_id", sa.String(length=64), nullable=True),
        sa.Column("complaint_id", sa.String(length=16), nullable=True),
        sa.Column("span_id", sa.String(length=64), nullable=True),
        sa.Column("parent_span_id", sa.String(length=64), nullable=True),
        sa.Column("component_id", sa.String(length=64), nullable=False),
        sa.Column("component_type", sa.String(length=32), nullable=False),
        sa.Column("event_type", sa.String(length=64), nullable=False),
        sa.Column("status", sa.String(length=24), nullable=False),
        sa.Column("provider_name", sa.String(length=64), nullable=True),
        sa.Column("model_name", sa.String(length=128), nullable=True),
        sa.Column("latency_ms", sa.Float(), nullable=True),
        sa.Column("prompt_tokens", sa.Integer(), nullable=True),
        sa.Column("completion_tokens", sa.Integer(), nullable=True),
        sa.Column("total_tokens", sa.Integer(), nullable=True),
        sa.Column(
            "input_summary",
            postgresql.JSONB(astext_type=sa.Text()),
            nullable=False,
            server_default=sa.text("'{}'::jsonb"),
        ),
        sa.Column(
            "output_summary",
            postgresql.JSONB(astext_type=sa.Text()),
            nullable=False,
            server_default=sa.text("'{}'::jsonb"),
        ),
        sa.Column("error_code", sa.String(length=64), nullable=True),
        sa.Column("error_detail", sa.String(length=255), nullable=True),
        sa.Column("started_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("completed_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.text("now()"),
        ),
        sa.PrimaryKeyConstraint("event_id"),
        sa.CheckConstraint("char_length(btrim(execution_id)) > 0", name="exec_id_nonempty"),
        sa.CheckConstraint("char_length(btrim(component_id)) > 0", name="comp_id_nonempty"),
        sa.CheckConstraint(
            "status IN ('running', 'completed', 'failed', 'skipped', 'awaiting_human')",
            name="valid_exec_status",
        ),
    )
    op.create_index(
        "ix_ai_exec_traces_execution_id",
        "ai_execution_traces",
        ["execution_id", "started_at"],
    )
    op.create_index(
        "ix_ai_exec_traces_complaint_id",
        "ai_execution_traces",
        ["complaint_id", sa.text("created_at DESC")],
    )
    op.create_index(
        "ix_ai_exec_traces_created_at",
        "ai_execution_traces",
        [sa.text("created_at DESC")],
    )


def downgrade() -> None:
    """Drop ai_execution_traces indexes and table cleanly."""
    op.drop_index("ix_ai_exec_traces_created_at", table_name="ai_execution_traces")
    op.drop_index("ix_ai_exec_traces_complaint_id", table_name="ai_execution_traces")
    op.drop_index("ix_ai_exec_traces_execution_id", table_name="ai_execution_traces")
    op.drop_table("ai_execution_traces")
