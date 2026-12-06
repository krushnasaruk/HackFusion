"""Initial PostgreSQL schema for categories, complaints, sessions, and audit logs.

Revision ID: 0001_initial_schema
Revises:
Create Date: 2026-12-03 19:45:00+00:00
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from alembic import op
from app.models.complaint import TEMPORARY_CATEGORY_CATALOGUE
from app.models.enums import Language

revision: str = "0001_initial_schema"
down_revision: str | Sequence[str] | None = None
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    """Create initial durable tables, constraints, indexes, triggers, and temp categories."""
    op.create_table(
        "categories",
        sa.Column("code", sa.String(length=40), nullable=False),
        sa.Column("label_en", sa.String(length=120), nullable=False),
        sa.Column("label_hi", sa.String(length=120), nullable=False),
        sa.Column("label_mr", sa.String(length=120), nullable=False),
        sa.Column("is_active", sa.Boolean(), server_default=sa.text("true"), nullable=False),
        sa.Column("sort_order", sa.Integer(), server_default=sa.text("0"), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.CheckConstraint("char_length(btrim(code)) >= 2", name="code_min_length"),
        sa.CheckConstraint("char_length(btrim(label_en)) > 0", name="label_en_nonempty"),
        sa.CheckConstraint("char_length(btrim(label_hi)) > 0", name="label_hi_nonempty"),
        sa.CheckConstraint("char_length(btrim(label_mr)) > 0", name="label_mr_nonempty"),
        sa.PrimaryKeyConstraint("code", name="pk_categories"),
    )

    op.create_table(
        "complaints",
        sa.Column("id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("complaint_id", sa.String(length=16), nullable=False),
        sa.Column("channel", sa.String(length=32), nullable=False),
        sa.Column("channel_user_key", sa.String(length=128), nullable=False),
        sa.Column(
            "channel_identity_verified",
            sa.Boolean(),
            server_default=sa.text("false"),
            nullable=False,
        ),
        sa.Column("language", sa.String(length=8), nullable=False),
        sa.Column("category_code", sa.String(length=40), nullable=False),
        sa.Column("category_label", sa.String(length=120), nullable=False),
        sa.Column("description", sa.Text(), nullable=False),
        sa.Column("location", sa.String(length=255), nullable=False),
        sa.Column("urgency", sa.String(length=16), nullable=False),
        sa.Column("status", sa.String(length=32), nullable=False),
        sa.Column("confirmed_by_submitter", sa.Boolean(), nullable=False),
        sa.Column("submission_idempotency_key", sa.String(length=128), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint("confirmed_by_submitter IS TRUE", name="confirmed_true"),
        sa.CheckConstraint(
            "channel IN ('telegram', 'whatsapp', 'web', 'api')",
            name="valid_channel",
        ),
        sa.CheckConstraint("language IN ('en', 'hi', 'mr')", name="valid_language"),
        sa.CheckConstraint(
            "urgency IN ('low', 'normal', 'high', 'urgent')",
            name="valid_urgency",
        ),
        sa.CheckConstraint(
            "status IN ('awaiting_review', 'under_review', 'resolved', 'closed')",
            name="valid_status",
        ),
        sa.CheckConstraint(
            "char_length(btrim(channel_user_key)) > 0",
            name="user_key_nonempty",
        ),
        sa.CheckConstraint(
            "char_length(btrim(description)) > 0",
            name="description_nonempty",
        ),
        sa.CheckConstraint(
            "char_length(btrim(location)) > 0",
            name="location_nonempty",
        ),
        sa.ForeignKeyConstraint(
            ["category_code"],
            ["categories.code"],
            name="fk_complaints_category_code_categories",
            ondelete="RESTRICT",
        ),
        sa.PrimaryKeyConstraint("id", name="pk_complaints"),
        sa.UniqueConstraint("complaint_id", name="uq_complaints_complaint_id"),
    )
    op.create_index(
        "ix_complaints_idempotency_unique",
        "complaints",
        ["channel", "channel_user_key", "submission_idempotency_key"],
        unique=True,
        postgresql_where=sa.text("submission_idempotency_key IS NOT NULL"),
    )
    op.create_index(
        "ix_complaints_channel_user_created",
        "complaints",
        ["channel", "channel_user_key", sa.text("created_at DESC")],
        unique=False,
    )
    op.create_index("ix_complaints_status", "complaints", ["status"], unique=False)
    op.create_index("ix_complaints_created_at", "complaints", ["created_at"], unique=False)

    op.create_table(
        "conversation_sessions",
        sa.Column("id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("channel", sa.String(length=32), nullable=False),
        sa.Column("channel_user_key", sa.String(length=128), nullable=False),
        sa.Column("current_state", sa.String(length=32), nullable=False),
        sa.Column("selected_language", sa.String(length=8), nullable=True),
        sa.Column(
            "draft_payload",
            postgresql.JSONB(astext_type=sa.Text()),
            server_default=sa.text("'{}'::jsonb"),
            nullable=False,
        ),
        sa.Column("submission_idempotency_key", sa.String(length=128), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=True),
        sa.CheckConstraint(
            "channel IN ('telegram', 'whatsapp', 'web', 'api')",
            name="valid_channel",
        ),
        sa.CheckConstraint(
            "current_state IN ("
            "'idle', 'language_selection', 'description', 'category', "
            "'location', 'urgency', 'confirmation', 'completed', 'cancelled'"
            ")",
            name="valid_state",
        ),
        sa.CheckConstraint(
            "selected_language IS NULL OR selected_language IN ('en', 'hi', 'mr')",
            name="valid_language",
        ),
        sa.CheckConstraint(
            "char_length(btrim(channel_user_key)) > 0",
            name="user_key_nonempty",
        ),
        sa.PrimaryKeyConstraint("id", name="pk_conversation_sessions"),
        sa.UniqueConstraint(
            "channel",
            "channel_user_key",
            name="uq_conversation_sessions_channel_user",
        ),
    )
    op.create_index(
        "ix_conversation_sessions_expires_at",
        "conversation_sessions",
        ["expires_at"],
        unique=False,
        postgresql_where=sa.text("expires_at IS NOT NULL"),
    )

    op.create_table(
        "audit_logs",
        sa.Column("id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("actor_type", sa.String(length=32), nullable=False),
        sa.Column("actor_id", sa.String(length=128), nullable=False),
        sa.Column("action", sa.String(length=128), nullable=False),
        sa.Column("entity_type", sa.String(length=64), nullable=False),
        sa.Column("entity_id", sa.String(length=64), nullable=True),
        sa.Column("component_id", sa.String(length=128), nullable=True),
        sa.Column("reason", sa.Text(), nullable=True),
        sa.Column("confidence", sa.Float(), nullable=True),
        sa.Column("request_id", sa.String(length=64), nullable=True),
        sa.Column(
            "metadata",
            postgresql.JSONB(astext_type=sa.Text()),
            server_default=sa.text("'{}'::jsonb"),
            nullable=False,
        ),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint(
            "actor_type IN ('user', 'system', 'ai_system')",
            name="valid_actor_type",
        ),
        sa.CheckConstraint(
            "char_length(btrim(actor_id)) > 0",
            name="actor_id_nonempty",
        ),
        sa.CheckConstraint(
            "char_length(btrim(action)) > 0",
            name="action_nonempty",
        ),
        sa.CheckConstraint(
            "confidence IS NULL OR (confidence >= 0.0 AND confidence <= 1.0)",
            name="confidence_range",
        ),
        sa.CheckConstraint(
            "actor_type <> 'ai_system' OR ("
            "component_id IS NOT NULL AND char_length(btrim(component_id)) > 0 "
            "AND reason IS NOT NULL AND char_length(btrim(reason)) > 0"
            ")",
            name="ai_system_invariants",
        ),
        sa.PrimaryKeyConstraint("id", name="pk_audit_logs"),
    )
    op.create_index(
        "ix_audit_logs_entity",
        "audit_logs",
        ["entity_type", "entity_id", "created_at"],
        unique=False,
    )
    op.create_index("ix_audit_logs_created_at", "audit_logs", ["created_at"], unique=False)

    # Enforce append-only immutability on audit_logs against UPDATE/DELETE.
    op.execute(
        """
        CREATE OR REPLACE FUNCTION prevent_audit_log_mutation()
        RETURNS trigger
        LANGUAGE plpgsql
        AS $$
        BEGIN
            RAISE EXCEPTION 'audit_logs records are immutable and cannot be modified or deleted';
        END;
        $$;
        """
    )
    op.execute(
        """
        CREATE TRIGGER trg_audit_logs_immutable
        BEFORE UPDATE OR DELETE ON audit_logs
        FOR EACH ROW
        EXECUTE FUNCTION prevent_audit_log_mutation();
        """
    )

    # Seed ONLY the existing temporary Phase 2 category catalogue.
    categories_seed = sa.table(
        "categories",
        sa.column("code", sa.String),
        sa.column("label_en", sa.String),
        sa.column("label_hi", sa.String),
        sa.column("label_mr", sa.String),
        sa.column("is_active", sa.Boolean),
        sa.column("sort_order", sa.Integer),
    )
    op.bulk_insert(
        categories_seed,
        [
            {
                "code": cat.code,
                "label_en": cat.labels[Language.EN],
                "label_hi": cat.labels[Language.HI],
                "label_mr": cat.labels[Language.MR],
                "is_active": True,
                "sort_order": index,
            }
            for index, cat in enumerate(TEMPORARY_CATEGORY_CATALOGUE, start=1)
        ],
    )


def downgrade() -> None:
    """Drop triggers, indexes, and Phase 3 tables cleanly."""
    op.execute("DROP TRIGGER IF EXISTS trg_audit_logs_immutable ON audit_logs;")
    op.execute("DROP FUNCTION IF EXISTS prevent_audit_log_mutation();")

    op.drop_index("ix_audit_logs_created_at", table_name="audit_logs")
    op.drop_index("ix_audit_logs_entity", table_name="audit_logs")
    op.drop_table("audit_logs")

    op.drop_index("ix_conversation_sessions_expires_at", table_name="conversation_sessions")
    op.drop_table("conversation_sessions")

    op.drop_index("ix_complaints_created_at", table_name="complaints")
    op.drop_index("ix_complaints_status", table_name="complaints")
    op.drop_index("ix_complaints_channel_user_created", table_name="complaints")
    op.drop_index("ix_complaints_idempotency_unique", table_name="complaints")
    op.drop_table("complaints")

    op.drop_table("categories")
