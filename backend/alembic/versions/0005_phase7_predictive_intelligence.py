"""Additive Phase 7 migration for SLA predictions, model runs, and proactive recommendations.

Revision ID: 0005_phase7_predictive
Revises: 0004_phase6_pgvector_incidents
Create Date: 2026-12-03 22:25:00+00:00
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from alembic import op

revision: str = "0005_phase7_predictive"
down_revision: str | Sequence[str] | None = "0004_phase6_pgvector_incidents"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    """Create additive Phase 7 prediction registry, SLA prediction, and recommendation tables."""
    op.create_table(
        "predictive_model_runs",
        sa.Column("id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("model_version", sa.String(length=64), nullable=False),
        sa.Column("model_family", sa.String(length=64), nullable=False),
        sa.Column("feature_schema_version", sa.String(length=64), nullable=False),
        sa.Column("training_dataset_version", sa.String(length=64), nullable=False),
        sa.Column("dataset_origin", sa.String(length=32), nullable=False),
        sa.Column("is_experimental", sa.Boolean(), server_default=sa.text("true"), nullable=False),
        sa.Column("artifact_path", sa.String(length=255), nullable=True),
        sa.Column("artifact_checksum_sha256", sa.String(length=64), nullable=False),
        sa.Column("train_sample_count", sa.Integer(), nullable=False),
        sa.Column("validation_sample_count", sa.Integer(), nullable=False),
        sa.Column("test_sample_count", sa.Integer(), nullable=False),
        sa.Column(
            "metrics",
            postgresql.JSONB(astext_type=sa.Text()),
            server_default=sa.text("'{}'::jsonb"),
            nullable=False,
        ),
        sa.Column(
            "training_config",
            postgresql.JSONB(astext_type=sa.Text()),
            server_default=sa.text("'{}'::jsonb"),
            nullable=False,
        ),
        sa.Column("is_active", sa.Boolean(), server_default=sa.text("false"), nullable=False),
        sa.Column("trained_by", sa.String(length=128), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.CheckConstraint(
            "char_length(btrim(model_version)) > 0",
            name="version_nonempty",
        ),
        sa.CheckConstraint(
            "char_length(btrim(model_family)) > 0",
            name="family_nonempty",
        ),
        sa.CheckConstraint(
            "dataset_origin IN ('synthetic', 'institutional', 'mixed')",
            name="valid_dataset_origin",
        ),
        sa.CheckConstraint(
            "train_sample_count >= 0",
            name="train_count_nonneg",
        ),
        sa.CheckConstraint(
            "validation_sample_count >= 0",
            name="val_count_nonneg",
        ),
        sa.CheckConstraint(
            "test_sample_count >= 0",
            name="test_count_nonneg",
        ),
        sa.PrimaryKeyConstraint("id", name="pk_predictive_model_runs"),
        sa.UniqueConstraint("model_version", name="uq_predictive_model_runs_version"),
    )
    op.create_index(
        "ix_predictive_model_runs_single_active",
        "predictive_model_runs",
        ["is_active"],
        unique=True,
        postgresql_where=sa.text("is_active IS TRUE"),
    )

    op.create_table(
        "complaint_sla_predictions",
        sa.Column("id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("complaint_id", sa.String(length=16), nullable=False),
        sa.Column("model_version", sa.String(length=64), nullable=False),
        sa.Column("feature_schema_version", sa.String(length=64), nullable=False),
        sa.Column("prediction_status", sa.String(length=32), nullable=False),
        sa.Column("is_experimental", sa.Boolean(), server_default=sa.text("true"), nullable=False),
        sa.Column(
            "is_already_overdue", sa.Boolean(), server_default=sa.text("false"), nullable=False
        ),
        sa.Column("predicted_resolution_days", sa.Float(), nullable=True),
        sa.Column("sla_target_days", sa.Float(), nullable=True),
        sa.Column("sla_breach_probability", sa.Float(), nullable=True),
        sa.Column("resolution_within_sla_probability", sa.Float(), nullable=True),
        sa.Column("estimated_delay_days", sa.Float(), nullable=True),
        sa.Column("estimated_delay_range_min_days", sa.Float(), nullable=True),
        sa.Column("estimated_delay_range_max_days", sa.Float(), nullable=True),
        sa.Column("risk_level", sa.String(length=32), nullable=False),
        sa.Column(
            "contributing_factors",
            postgresql.JSONB(astext_type=sa.Text()),
            server_default=sa.text("'[]'::jsonb"),
            nullable=False,
        ),
        sa.Column(
            "feature_snapshot",
            postgresql.JSONB(astext_type=sa.Text()),
            server_default=sa.text("'{}'::jsonb"),
            nullable=False,
        ),
        sa.Column("insufficient_data_reason", sa.Text(), nullable=True),
        sa.Column("requested_by_actor_id", sa.String(length=128), nullable=False),
        sa.Column("prediction_timestamp", sa.DateTime(timezone=True), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.CheckConstraint(
            "prediction_status IN ('completed', 'insufficient_data', 'unavailable')",
            name="valid_prediction_status",
        ),
        sa.CheckConstraint(
            "predicted_resolution_days IS NULL OR predicted_resolution_days >= 0.0",
            name="valid_pred_days",
        ),
        sa.CheckConstraint(
            "sla_target_days IS NULL OR sla_target_days > 0.0",
            name="valid_sla_target",
        ),
        sa.CheckConstraint(
            "sla_breach_probability IS NULL OR "
            "(sla_breach_probability >= 0.0 AND sla_breach_probability <= 1.0)",
            name="valid_breach_prob",
        ),
        sa.CheckConstraint(
            "resolution_within_sla_probability IS NULL OR "
            "(resolution_within_sla_probability >= 0.0 AND "
            "resolution_within_sla_probability <= 1.0)",
            name="valid_within_sla_prob",
        ),
        sa.CheckConstraint(
            "estimated_delay_days IS NULL OR estimated_delay_days >= 0.0",
            name="valid_delay_days",
        ),
        sa.CheckConstraint(
            "risk_level IN ('low', 'moderate', 'high', 'critical', 'insufficient_evidence')",
            name="valid_risk_level",
        ),
        sa.ForeignKeyConstraint(
            ["complaint_id"],
            ["complaints.complaint_id"],
            name="fk_comp_sla_pred_complaint_id",
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name="pk_complaint_sla_predictions"),
    )
    op.create_index(
        "ix_complaint_sla_predictions_comp_time",
        "complaint_sla_predictions",
        ["complaint_id", sa.text("prediction_timestamp DESC")],
    )
    op.create_index(
        "ix_complaint_sla_predictions_risk",
        "complaint_sla_predictions",
        ["risk_level"],
    )

    op.create_table(
        "proactive_recommendations",
        sa.Column("recommendation_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("recommendation_type", sa.String(length=48), nullable=False),
        sa.Column("target_type", sa.String(length=32), nullable=False),
        sa.Column("target_id", sa.String(length=128), nullable=False),
        sa.Column("complaint_id", sa.String(length=16), nullable=True),
        sa.Column("department_code", sa.String(length=64), nullable=True),
        sa.Column("incident_id", postgresql.UUID(as_uuid=True), nullable=True),
        sa.Column("risk_level", sa.String(length=32), nullable=False),
        sa.Column("title", sa.String(length=240), nullable=False),
        sa.Column("reason", sa.Text(), nullable=False),
        sa.Column(
            "supporting_evidence",
            postgresql.JSONB(astext_type=sa.Text()),
            server_default=sa.text("'{}'::jsonb"),
            nullable=False,
        ),
        sa.Column(
            "requires_human_authorization",
            sa.Boolean(),
            server_default=sa.text("true"),
            nullable=False,
        ),
        sa.Column(
            "status",
            sa.String(length=32),
            server_default=sa.text("'pending_review'"),
            nullable=False,
        ),
        sa.Column("reviewed_by_actor_id", sa.String(length=128), nullable=True),
        sa.Column("review_notes", sa.Text(), nullable=True),
        sa.Column("reviewed_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("source_component", sa.String(length=128), nullable=False),
        sa.Column("model_version", sa.String(length=64), nullable=True),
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
            "recommendation_type IN ("
            "'priority_review', 'supervisor_notification', 'department_workload_review', "
            "'incident_investigation', 'human_follow_up', 'sla_risk_monitoring'"
            ")",
            name="valid_rec_type",
        ),
        sa.CheckConstraint(
            "target_type IN ('complaint', 'department', 'incident', 'locality')",
            name="valid_target_type",
        ),
        sa.CheckConstraint(
            "risk_level IN ('low', 'moderate', 'high', 'critical', 'insufficient_evidence')",
            name="valid_rec_risk_level",
        ),
        sa.CheckConstraint(
            "char_length(btrim(reason)) > 0",
            name="reason_nonempty",
        ),
        sa.CheckConstraint(
            "requires_human_authorization IS TRUE",
            name="human_auth_required",
        ),
        sa.CheckConstraint(
            "status IN ('pending_review', 'approved', 'rejected', 'dismissed')",
            name="valid_rec_status",
        ),
        sa.ForeignKeyConstraint(
            ["complaint_id"],
            ["complaints.complaint_id"],
            name="fk_proactive_rec_complaint_id",
            ondelete="SET NULL",
        ),
        sa.ForeignKeyConstraint(
            ["incident_id"],
            ["incidents.incident_id"],
            name="fk_proactive_rec_incident_id",
            ondelete="SET NULL",
        ),
        sa.PrimaryKeyConstraint("recommendation_id", name="pk_proactive_recommendations"),
    )
    op.create_index(
        "ix_proactive_recommendations_status_risk",
        "proactive_recommendations",
        ["status", "risk_level"],
    )
    op.create_index(
        "ix_proactive_recommendations_target",
        "proactive_recommendations",
        ["target_type", "target_id"],
    )
    op.create_index(
        "ix_proactive_recommendations_complaint_id",
        "proactive_recommendations",
        ["complaint_id"],
    )


def downgrade() -> None:
    """Cleanly remove Phase 7 prediction and proactive recommendation tables."""
    op.drop_index(
        "ix_proactive_recommendations_complaint_id", table_name="proactive_recommendations"
    )
    op.drop_index("ix_proactive_recommendations_target", table_name="proactive_recommendations")
    op.drop_index(
        "ix_proactive_recommendations_status_risk", table_name="proactive_recommendations"
    )
    op.drop_table("proactive_recommendations")

    op.drop_index("ix_complaint_sla_predictions_risk", table_name="complaint_sla_predictions")
    op.drop_index("ix_complaint_sla_predictions_comp_time", table_name="complaint_sla_predictions")
    op.drop_table("complaint_sla_predictions")

    op.drop_index("ix_predictive_model_runs_single_active", table_name="predictive_model_runs")
    op.drop_table("predictive_model_runs")
