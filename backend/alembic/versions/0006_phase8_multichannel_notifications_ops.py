"""Additive Phase 8 migration for multi-channel workflows, notifications, and ops tracking.

Revision ID: 0006_phase8_multichannel_ops
Revises: 0005_phase7_predictive
Create Date: 2026-12-03 23:25:00+00:00
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from alembic import op

revision: str = "0006_phase8_multichannel_ops"
down_revision: str | Sequence[str] | None = "0005_phase7_predictive"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    """Extend complaints lifecycle columns/statuses and create Phase 8 operational tables."""
    op.add_column(
        "complaints",
        sa.Column("assigned_department_code", sa.String(length=64), nullable=True),
    )
    op.add_column(
        "complaints",
        sa.Column("assigned_officer_id", sa.String(length=128), nullable=True),
    )
    op.add_column(
        "complaints",
        sa.Column("assigned_at", sa.DateTime(timezone=True), nullable=True),
    )
    op.add_column(
        "complaints",
        sa.Column("resolution_summary", sa.Text(), nullable=True),
    )
    op.add_column(
        "complaints",
        sa.Column("resolution_proposed_by", sa.String(length=128), nullable=True),
    )
    op.add_column(
        "complaints",
        sa.Column("resolution_proposed_at", sa.DateTime(timezone=True), nullable=True),
    )
    op.add_column(
        "complaints",
        sa.Column("citizen_resolution_confirmed_at", sa.DateTime(timezone=True), nullable=True),
    )
    op.add_column(
        "complaints",
        sa.Column(
            "dispute_count",
            sa.Integer(),
            server_default=sa.text("0"),
            nullable=False,
        ),
    )
    op.add_column(
        "complaints",
        sa.Column("last_disputed_at", sa.DateTime(timezone=True), nullable=True),
    )
    op.add_column(
        "complaints",
        sa.Column("last_dispute_reason", sa.Text(), nullable=True),
    )

    op.drop_constraint("valid_status", "complaints", type_="check")
    op.create_check_constraint(
        "valid_status",
        "complaints",
        "status IN ("
        "'awaiting_review', 'under_review', 'clarification_requested', "
        "'resolution_proposed', 'resolved', 'reopened', 'closed'"
        ")",
    )
    op.create_check_constraint(
        "dispute_count_nonneg",
        "complaints",
        "dispute_count >= 0",
    )
    op.create_index(
        "ix_complaints_assigned_department",
        "complaints",
        ["assigned_department_code"],
    )

    op.create_table(
        "complaint_communications",
        sa.Column("id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("complaint_id", sa.String(length=16), nullable=False),
        sa.Column("entry_type", sa.String(length=48), nullable=False),
        sa.Column("visibility", sa.String(length=32), nullable=False),
        sa.Column("author_actor_type", sa.String(length=32), nullable=False),
        sa.Column("author_actor_id", sa.String(length=128), nullable=False),
        sa.Column("body", sa.Text(), nullable=False),
        sa.Column(
            "metadata",
            postgresql.JSONB(astext_type=sa.Text()),
            server_default=sa.text("'{}'::jsonb"),
            nullable=False,
        ),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.CheckConstraint(
            "entry_type IN ("
            "'internal_note', 'clarification_request', 'clarification_response', "
            "'resolution_proposal', 'resolution_dispute', 'escalation_note'"
            ")",
            name="valid_entry_type",
        ),
        sa.CheckConstraint(
            "visibility IN ('staff_only', 'citizen_visible')",
            name="valid_visibility",
        ),
        sa.CheckConstraint(
            "entry_type NOT IN ('internal_note', 'escalation_note') OR visibility = 'staff_only'",
            name="internal_notes_staff_only",
        ),
        sa.CheckConstraint(
            "author_actor_type IN ('user', 'system', 'ai_system')",
            name="valid_actor_type",
        ),
        sa.CheckConstraint(
            "char_length(btrim(author_actor_id)) > 0",
            name="actor_id_nonempty",
        ),
        sa.CheckConstraint("char_length(btrim(body)) > 0", name="body_nonempty"),
        sa.ForeignKeyConstraint(
            ["complaint_id"],
            ["complaints.complaint_id"],
            name="fk_comp_comm_complaint_id",
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name="pk_complaint_communications"),
    )
    op.create_index(
        "ix_complaint_communications_comp_time",
        "complaint_communications",
        ["complaint_id", "created_at"],
    )

    op.create_table(
        "webhook_events",
        sa.Column("id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("channel", sa.String(length=32), nullable=False),
        sa.Column("external_message_id", sa.String(length=160), nullable=False),
        sa.Column("event_kind", sa.String(length=32), nullable=False),
        sa.Column("channel_user_key_masked", sa.String(length=128), nullable=False),
        sa.Column("payload_hash", sa.String(length=64), nullable=False),
        sa.Column("processing_status", sa.String(length=32), nullable=False),
        sa.Column("complaint_id", sa.String(length=16), nullable=True),
        sa.Column("error_code", sa.String(length=64), nullable=True),
        sa.Column(
            "received_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column("processed_at", sa.DateTime(timezone=True), nullable=True),
        sa.CheckConstraint(
            "channel IN ('telegram', 'whatsapp', 'web', 'api')",
            name="valid_channel",
        ),
        sa.CheckConstraint(
            "event_kind IN ('inbound_message', 'delivery_status', 'webhook_callback')",
            name="valid_event_kind",
        ),
        sa.CheckConstraint(
            "processing_status IN ('received', 'processed', 'failed', 'duplicate')",
            name="valid_processing_status",
        ),
        sa.CheckConstraint(
            "char_length(btrim(external_message_id)) > 0",
            name="ext_msg_id_nonempty",
        ),
        sa.ForeignKeyConstraint(
            ["complaint_id"],
            ["complaints.complaint_id"],
            name="fk_webhook_events_complaint_id",
            ondelete="SET NULL",
        ),
        sa.PrimaryKeyConstraint("id", name="pk_webhook_events"),
        sa.UniqueConstraint(
            "channel",
            "external_message_id",
            "event_kind",
            name="uq_webhook_events_dedupe",
        ),
    )
    op.create_index(
        "ix_webhook_events_status_received",
        "webhook_events",
        ["processing_status", "received_at"],
    )

    op.create_table(
        "notifications",
        sa.Column("notification_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("complaint_id", sa.String(length=16), nullable=True),
        sa.Column("recipient_channel", sa.String(length=32), nullable=False),
        sa.Column("recipient_user_ref", sa.String(length=128), nullable=False),
        sa.Column("event_type", sa.String(length=48), nullable=False),
        sa.Column("template_key", sa.String(length=64), nullable=False),
        sa.Column("language", sa.String(length=8), nullable=False),
        sa.Column("subject", sa.String(length=240), nullable=False),
        sa.Column("body", sa.Text(), nullable=False),
        sa.Column(
            "is_sensitive_redacted",
            sa.Boolean(),
            server_default=sa.text("false"),
            nullable=False,
        ),
        sa.Column(
            "delivery_status",
            sa.String(length=32),
            server_default=sa.text("'pending'"),
            nullable=False,
        ),
        sa.Column(
            "attempt_count",
            sa.Integer(),
            server_default=sa.text("0"),
            nullable=False,
        ),
        sa.Column(
            "max_attempts",
            sa.Integer(),
            server_default=sa.text("3"),
            nullable=False,
        ),
        sa.Column("idempotency_key", sa.String(length=160), nullable=True),
        sa.Column("provider_message_id", sa.String(length=160), nullable=True),
        sa.Column("last_error_code", sa.String(length=64), nullable=True),
        sa.Column("last_error_detail", sa.Text(), nullable=True),
        sa.Column(
            "metadata",
            postgresql.JSONB(astext_type=sa.Text()),
            server_default=sa.text("'{}'::jsonb"),
            nullable=False,
        ),
        sa.Column("read_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("sent_at", sa.DateTime(timezone=True), nullable=True),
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
        sa.CheckConstraint(
            "recipient_channel IN ('in_app', 'telegram', 'whatsapp', 'email', 'sms')",
            name="valid_recipient_channel",
        ),
        sa.CheckConstraint(
            "event_type IN ("
            "'complaint_registered', 'complaint_assigned', 'status_changed', "
            "'clarification_requested', 'clarification_received', 'sla_warning', "
            "'escalation', 'resolution_proposed', 'resolution_confirmed', "
            "'resolution_disputed', 'complaint_reopened'"
            ")",
            name="valid_event_type",
        ),
        sa.CheckConstraint("language IN ('en', 'hi', 'mr')", name="valid_language"),
        sa.CheckConstraint(
            "delivery_status IN ('pending', 'sent', 'delivered', 'failed', 'skipped', 'read')",
            name="valid_delivery_status",
        ),
        sa.CheckConstraint("attempt_count >= 0", name="attempt_nonneg"),
        sa.CheckConstraint("max_attempts >= 1", name="max_attempts_pos"),
        sa.CheckConstraint("char_length(btrim(body)) > 0", name="body_nonempty"),
        sa.ForeignKeyConstraint(
            ["complaint_id"],
            ["complaints.complaint_id"],
            name="fk_notifications_complaint_id",
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("notification_id", name="pk_notifications"),
    )
    op.create_index(
        "ix_notifications_recipient_created",
        "notifications",
        ["recipient_channel", "recipient_user_ref", sa.text("created_at DESC")],
    )
    op.create_index(
        "ix_notifications_provider_msg_id",
        "notifications",
        ["provider_message_id"],
    )
    op.create_index(
        "ix_notifications_idempotency_unique",
        "notifications",
        ["recipient_channel", "recipient_user_ref", "idempotency_key"],
        unique=True,
        postgresql_where=sa.text("idempotency_key IS NOT NULL"),
    )

    op.create_table(
        "notification_preferences",
        sa.Column("id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("channel", sa.String(length=32), nullable=False),
        sa.Column("user_ref", sa.String(length=128), nullable=False),
        sa.Column(
            "preferred_language",
            sa.String(length=8),
            server_default=sa.text("'en'"),
            nullable=False,
        ),
        sa.Column(
            "in_app_enabled",
            sa.Boolean(),
            server_default=sa.text("true"),
            nullable=False,
        ),
        sa.Column(
            "telegram_enabled",
            sa.Boolean(),
            server_default=sa.text("true"),
            nullable=False,
        ),
        sa.Column(
            "whatsapp_enabled",
            sa.Boolean(),
            server_default=sa.text("true"),
            nullable=False,
        ),
        sa.Column(
            "email_enabled",
            sa.Boolean(),
            server_default=sa.text("false"),
            nullable=False,
        ),
        sa.Column(
            "sms_enabled",
            sa.Boolean(),
            server_default=sa.text("false"),
            nullable=False,
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.CheckConstraint(
            "channel IN ('telegram', 'whatsapp', 'web', 'api')",
            name="valid_channel",
        ),
        sa.CheckConstraint("preferred_language IN ('en', 'hi', 'mr')", name="valid_language"),
        sa.CheckConstraint("char_length(btrim(user_ref)) > 0", name="user_ref_nonempty"),
        sa.PrimaryKeyConstraint("id", name="pk_notification_preferences"),
        sa.UniqueConstraint("channel", "user_ref", name="uq_notification_prefs_channel_user"),
    )


def downgrade() -> None:
    """Revert Phase 8 tables and additive complaint columns."""
    op.drop_table("notification_preferences")
    op.drop_index("ix_notifications_idempotency_unique", table_name="notifications")
    op.drop_index("ix_notifications_provider_msg_id", table_name="notifications")
    op.drop_index("ix_notifications_recipient_created", table_name="notifications")
    op.drop_table("notifications")
    op.drop_index("ix_webhook_events_status_received", table_name="webhook_events")
    op.drop_table("webhook_events")
    op.drop_index("ix_complaint_communications_comp_time", table_name="complaint_communications")
    op.drop_table("complaint_communications")

    op.drop_index("ix_complaints_assigned_department", table_name="complaints")
    op.execute(
        "UPDATE complaints SET status = 'under_review' "
        "WHERE status IN ('clarification_requested', 'resolution_proposed', 'reopened')"
    )
    op.drop_constraint("dispute_count_nonneg", "complaints", type_="check")
    op.drop_constraint("valid_status", "complaints", type_="check")
    op.create_check_constraint(
        "valid_status",
        "complaints",
        "status IN ('awaiting_review', 'under_review', 'resolved', 'closed')",
    )
    for col in (
        "last_dispute_reason",
        "last_disputed_at",
        "dispute_count",
        "citizen_resolution_confirmed_at",
        "resolution_proposed_at",
        "resolution_proposed_by",
        "resolution_summary",
        "assigned_at",
        "assigned_officer_id",
        "assigned_department_code",
    ):
        op.drop_column("complaints", col)
