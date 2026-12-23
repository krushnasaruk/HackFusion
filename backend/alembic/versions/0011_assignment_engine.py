"""Add department_officers, complaint_assignments, and complaint routing/version columns."""

from __future__ import annotations

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from alembic import op

revision = "0011_assignment_engine"
down_revision = "0010_phase4_activation_features"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "complaints",
        sa.Column(
            "routing_status",
            sa.String(32),
            nullable=False,
            server_default=sa.text("'pending_routing'"),
        ),
    )
    op.add_column("complaints", sa.Column("routing_failure_reason", sa.Text(), nullable=True))
    op.add_column(
        "complaints",
        sa.Column("version", sa.Integer(), nullable=False, server_default=sa.text("1")),
    )
    op.execute(
        """
        UPDATE complaints
        SET routing_status = CASE
            WHEN assigned_department_code IS NULL THEN 'pending_routing'
            WHEN assigned_officer_id IS NULL THEN 'awaiting_officer'
            ELSE 'assigned'
        END
        """
    )
    op.create_check_constraint(
        "valid_routing_status",
        "complaints",
        "routing_status IN ('pending_routing', 'awaiting_officer', 'assigned')",
    )
    op.create_check_constraint("version_pos", "complaints", "version >= 1")

    op.create_table(
        "department_officers",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column("officer_id", sa.String(128), nullable=False),
        sa.Column("display_name", sa.String(160), nullable=False),
        sa.Column(
            "department_code",
            sa.String(64),
            sa.ForeignKey(
                "departments.department_code",
                name="fk_dept_officers_department_code",
                ondelete="RESTRICT",
            ),
            nullable=False,
        ),
        sa.Column("jurisdiction", sa.String(128), nullable=True),
        sa.Column("taluka", sa.String(128), nullable=True),
        sa.Column(
            "category_specializations",
            postgresql.JSONB(astext_type=sa.Text()),
            nullable=False,
            server_default=sa.text("'[]'::jsonb"),
        ),
        sa.Column("is_supervisor", sa.Boolean(), nullable=False, server_default=sa.text("false")),
        sa.Column("is_active", sa.Boolean(), nullable=False, server_default=sa.text("true")),
        sa.Column("is_available", sa.Boolean(), nullable=False, server_default=sa.text("true")),
        sa.Column(
            "max_active_workload",
            sa.Integer(),
            nullable=False,
            server_default=sa.text("10"),
        ),
        sa.Column("source_version", sa.String(64), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.func.now(),
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.func.now(),
        ),
        sa.UniqueConstraint("officer_id", name="uq_department_officers_officer_id"),
        sa.CheckConstraint(
            "char_length(btrim(officer_id)) >= 2",
            name="officer_id_min_length",
        ),
        sa.CheckConstraint(
            "char_length(btrim(display_name)) > 0",
            name="display_name_nonempty",
        ),
        sa.CheckConstraint(
            "max_active_workload >= 1 AND max_active_workload <= 500",
            name="valid_max_workload",
        ),
        sa.CheckConstraint(
            "char_length(btrim(source_version)) > 0",
            name="officer_source_version",
        ),
    )
    op.create_index(
        "ix_dept_officers_dept_active",
        "department_officers",
        ["department_code", "is_active", "is_available"],
    )

    op.create_table(
        "complaint_assignments",
        sa.Column("assignment_id", postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column(
            "complaint_id",
            sa.String(16),
            sa.ForeignKey(
                "complaints.complaint_id",
                name="fk_complaint_assignments_complaint_id",
                ondelete="CASCADE",
            ),
            nullable=False,
        ),
        sa.Column("previous_department_code", sa.String(64), nullable=True),
        sa.Column("new_department_code", sa.String(64), nullable=True),
        sa.Column("previous_officer_id", sa.String(128), nullable=True),
        sa.Column("new_officer_id", sa.String(128), nullable=True),
        sa.Column("assignment_source", sa.String(40), nullable=False),
        sa.Column("routing_status", sa.String(32), nullable=False),
        sa.Column("reason", sa.Text(), nullable=False),
        sa.Column("internal_remark", sa.Text(), nullable=True),
        sa.Column("actor_type", sa.String(32), nullable=False),
        sa.Column("actor_id", sa.String(128), nullable=False),
        sa.Column("policy_decision_id", postgresql.UUID(as_uuid=True), nullable=True),
        sa.Column("idempotency_key", sa.String(160), nullable=True),
        sa.Column(
            "metadata",
            postgresql.JSONB(astext_type=sa.Text()),
            nullable=False,
            server_default=sa.text("'{}'::jsonb"),
        ),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.func.now(),
        ),
        sa.CheckConstraint(
            "assignment_source IN ("
            "'automatic_policy', 'automatic_reclassification', 'manual_supervisor', "
            "'manual_officer', 'unassigned_fallback', 'officer_unassigned'"
            ")",
            name="valid_assignment_source",
        ),
        sa.CheckConstraint(
            "routing_status IN ('pending_routing', 'awaiting_officer', 'assigned')",
            name="valid_assignment_routing_status",
        ),
        sa.CheckConstraint(
            "actor_type IN ('user', 'system', 'ai_system')",
            name="assign_actor_type",
        ),
        sa.CheckConstraint(
            "char_length(btrim(reason)) > 0",
            name="assign_reason_nonempty",
        ),
    )
    op.create_index(
        "ix_complaint_assignments_complaint_created",
        "complaint_assignments",
        ["complaint_id", sa.text("created_at DESC")],
    )
    op.create_index(
        "ix_complaint_assignments_new_officer",
        "complaint_assignments",
        ["new_officer_id", sa.text("created_at DESC")],
    )
    op.create_index(
        "ix_complaint_assignments_idempotency",
        "complaint_assignments",
        ["idempotency_key"],
        unique=True,
        postgresql_where=sa.text("idempotency_key IS NOT NULL"),
    )
    # Normalize any legacy double-prefixed constraints on department_webhook_deliveries.
    op.execute(
        """
        DO $$
        DECLARE
            rec record;
        BEGIN
            FOR rec IN
                SELECT conname
                FROM pg_constraint
                WHERE conrelid = 'department_webhook_deliveries'::regclass
                  AND contype = 'c'
                  AND conname LIKE 'ck\\_department\\_webhook\\_deliveries\\_ck\\_%' ESCAPE '\\'
            LOOP
                EXECUTE format(
                    'ALTER TABLE department_webhook_deliveries RENAME CONSTRAINT %I TO %I',
                    rec.conname,
                    replace(
                        rec.conname,
                        'ck_department_webhook_deliveries_ck_',
                        'ck_'
                    )
                );
            END LOOP;
        END
        $$;
        """
    )


def downgrade() -> None:
    op.drop_index("ix_complaint_assignments_idempotency", table_name="complaint_assignments")
    op.drop_index("ix_complaint_assignments_new_officer", table_name="complaint_assignments")
    op.drop_index(
        "ix_complaint_assignments_complaint_created",
        table_name="complaint_assignments",
    )
    op.drop_table("complaint_assignments")
    op.drop_index("ix_dept_officers_dept_active", table_name="department_officers")
    op.drop_table("department_officers")
    op.drop_constraint("version_pos", "complaints", type_="check")
    op.drop_constraint("valid_routing_status", "complaints", type_="check")
    op.drop_column("complaints", "version")
    op.drop_column("complaints", "routing_failure_reason")
    op.drop_column("complaints", "routing_status")
