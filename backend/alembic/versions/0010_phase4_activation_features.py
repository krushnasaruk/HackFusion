"""Add department_webhook_deliveries table and complaint sentiment columns."""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "0010_phase4_activation_features"
down_revision = "0009_ai_observability_traces"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("complaints", sa.Column("sentiment_label", sa.String(32), nullable=True))
    op.add_column("complaints", sa.Column("sentiment_confidence", sa.Float(), nullable=True))
    op.add_column("complaints", sa.Column("sentiment_provider", sa.String(64), nullable=True))
    op.add_column(
        "complaints",
        sa.Column("sentiment_analyzed_at", sa.DateTime(timezone=True), nullable=True),
    )

    op.create_table(
        "department_webhook_deliveries",
        sa.Column("delivery_id", postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column("complaint_id", sa.String(16), nullable=False),
        sa.Column("department_code", sa.String(64), nullable=False),
        sa.Column("event_type", sa.String(64), nullable=False),
        sa.Column("endpoint_url", sa.String(255), nullable=False),
        sa.Column("delivery_status", sa.String(24), nullable=False),
        sa.Column("attempt_count", sa.Integer(), nullable=False, server_default=sa.text("0")),
        sa.Column("max_attempts", sa.Integer(), nullable=False, server_default=sa.text("3")),
        sa.Column("next_retry_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("http_status", sa.Integer(), nullable=True),
        sa.Column("error_code", sa.String(64), nullable=True),
        sa.Column("idempotency_key", sa.String(160), nullable=False),
        sa.Column(
            "payload",
            postgresql.JSONB(astext_type=sa.Text()),
            nullable=False,
            server_default=sa.text("'{}'::jsonb"),
        ),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("delivered_at", sa.DateTime(timezone=True), nullable=True),
        sa.UniqueConstraint("idempotency_key", name="uq_dept_wh_deliveries_idempotency"),
        sa.CheckConstraint("attempt_count >= 0", name="ck_department_webhook_deliveries_attempt"),
        sa.CheckConstraint("max_attempts >= 1", name="ck_department_webhook_deliveries_max_att"),
        sa.CheckConstraint(
            "delivery_status IN ('pending', 'delivered', 'failed', 'retry_scheduled')",
            name="ck_department_webhook_deliveries_status",
        ),
    )
    op.create_index(
        "ix_dept_wh_deliveries_complaint",
        "department_webhook_deliveries",
        ["complaint_id", sa.text("created_at DESC")],
    )
    op.create_index(
        "ix_dept_wh_deliveries_retry",
        "department_webhook_deliveries",
        ["delivery_status", "next_retry_at"],
    )


def downgrade() -> None:
    op.drop_index("ix_dept_wh_deliveries_retry", table_name="department_webhook_deliveries")
    op.drop_index("ix_dept_wh_deliveries_complaint", table_name="department_webhook_deliveries")
    op.drop_table("department_webhook_deliveries")
    op.drop_column("complaints", "sentiment_analyzed_at")
    op.drop_column("complaints", "sentiment_provider")
    op.drop_column("complaints", "sentiment_confidence")
    op.drop_column("complaints", "sentiment_label")
