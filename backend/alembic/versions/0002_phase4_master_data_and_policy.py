"""Additive Phase 4 schema for master data, departments, mappings, and policy engine.

Revision ID: 0002_phase4_master_data
Revises: 0001_initial_schema
Create Date: 2026-12-03 20:20:00+00:00
"""

from __future__ import annotations

import json
from collections.abc import Sequence
from datetime import UTC, datetime
from uuid import uuid4

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from alembic import op

revision: str = "0002_phase4_master_data"
down_revision: str | Sequence[str] | None = "0001_initial_schema"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    """Apply additive Phase 4 tables without altering existing Phase 1-3 rows."""
    # Safely widen category code length to 64 to align DB columns with API request limits.
    op.alter_column(
        "categories",
        "code",
        existing_type=sa.String(length=40),
        type_=sa.String(length=64),
        existing_nullable=False,
    )
    op.alter_column(
        "complaints",
        "category_code",
        existing_type=sa.String(length=40),
        type_=sa.String(length=64),
        existing_nullable=False,
    )

    op.create_table(
        "grievance_categories",
        sa.Column("id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("category_code", sa.String(length=64), nullable=False),
        sa.Column("category_name", sa.String(length=160), nullable=False),
        sa.Column("subcategory_code", sa.String(length=64), nullable=True),
        sa.Column("subcategory_name", sa.String(length=160), nullable=True),
        sa.Column("description", sa.Text(), server_default=sa.text("''"), nullable=False),
        sa.Column("is_sensitive", sa.Boolean(), nullable=False),
        sa.Column("requires_identity_hiding", sa.Boolean(), nullable=False),
        sa.Column("requires_human_review", sa.Boolean(), nullable=False),
        sa.Column("auto_resolution_allowed", sa.Boolean(), nullable=False),
        sa.Column("default_sla_days", sa.Integer(), nullable=False),
        sa.Column("is_active", sa.Boolean(), server_default=sa.text("true"), nullable=False),
        sa.Column("source_version", sa.String(length=64), nullable=False),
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
        sa.CheckConstraint("char_length(btrim(category_code)) >= 2", name="cat_code_min_length"),
        sa.CheckConstraint("char_length(btrim(category_name)) > 0", name="cat_name_nonempty"),
        sa.CheckConstraint(
            "(subcategory_code IS NULL AND subcategory_name IS NULL) OR "
            "(subcategory_code IS NOT NULL AND char_length(btrim(subcategory_code)) >= 2 "
            "AND subcategory_name IS NOT NULL AND char_length(btrim(subcategory_name)) > 0)",
            name="subcategory_pair_valid",
        ),
        sa.CheckConstraint(
            "default_sla_days >= 1 AND default_sla_days <= 365",
            name="valid_sla_days",
        ),
        sa.CheckConstraint(
            "(NOT is_sensitive) OR "
            "(requires_human_review IS TRUE AND auto_resolution_allowed IS FALSE)",
            name="sensitive_safety",
        ),
        sa.CheckConstraint(
            "char_length(btrim(source_version)) > 0",
            name="source_version_nonempty",
        ),
        sa.PrimaryKeyConstraint("id", name="pk_grievance_categories"),
    )
    op.create_index(
        "ix_grievance_categories_code_subcode_unique",
        "grievance_categories",
        ["category_code", sa.text("COALESCE(subcategory_code, '')")],
        unique=True,
    )
    op.create_index(
        "ix_grievance_categories_active",
        "grievance_categories",
        ["is_active"],
        unique=False,
    )

    op.create_table(
        "departments",
        sa.Column("id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("department_code", sa.String(length=64), nullable=False),
        sa.Column("department_name", sa.String(length=160), nullable=False),
        sa.Column("description", sa.Text(), server_default=sa.text("''"), nullable=False),
        sa.Column("jurisdiction", sa.String(length=128), nullable=False),
        sa.Column("taluka", sa.String(length=128), nullable=True),
        sa.Column("is_active", sa.Boolean(), server_default=sa.text("true"), nullable=False),
        sa.Column(
            "contact_channel_metadata",
            postgresql.JSONB(astext_type=sa.Text()),
            server_default=sa.text("'{}'::jsonb"),
            nullable=False,
        ),
        sa.Column("mock_webhook_endpoint", sa.String(length=255), nullable=True),
        sa.Column("source_version", sa.String(length=64), nullable=False),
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
        sa.CheckConstraint("char_length(btrim(department_code)) >= 2", name="dept_code_min_length"),
        sa.CheckConstraint("char_length(btrim(department_name)) > 0", name="dept_name_nonempty"),
        sa.CheckConstraint("char_length(btrim(jurisdiction)) > 0", name="jurisdiction_nonempty"),
        sa.CheckConstraint(
            "char_length(btrim(source_version)) > 0",
            name="source_version_nonempty",
        ),
        sa.PrimaryKeyConstraint("id", name="pk_departments"),
        sa.UniqueConstraint("department_code", name="uq_departments_department_code"),
    )
    op.create_index(
        "ix_departments_jurisdiction_taluka",
        "departments",
        ["jurisdiction", "taluka"],
        unique=False,
    )
    op.create_index("ix_departments_is_active", "departments", ["is_active"], unique=False)

    op.create_table(
        "category_department_mappings",
        sa.Column("id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("category_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("department_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("default_assignee", sa.String(length=160), nullable=True),
        sa.Column("priority", sa.Integer(), server_default=sa.text("100"), nullable=False),
        sa.Column("is_primary", sa.Boolean(), server_default=sa.text("false"), nullable=False),
        sa.Column("is_active", sa.Boolean(), server_default=sa.text("true"), nullable=False),
        sa.Column("source_version", sa.String(length=64), nullable=False),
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
        sa.CheckConstraint("priority >= 1", name="valid_priority"),
        sa.CheckConstraint(
            "char_length(btrim(source_version)) > 0",
            name="source_version_nonempty",
        ),
        sa.ForeignKeyConstraint(
            ["category_id"],
            ["grievance_categories.id"],
            name="fk_cat_dept_map_category_id",
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["department_id"],
            ["departments.id"],
            name="fk_cat_dept_map_department_id",
            ondelete="RESTRICT",
        ),
        sa.PrimaryKeyConstraint("id", name="pk_category_department_mappings"),
    )
    op.create_index(
        "ix_cat_dept_map_active_unique",
        "category_department_mappings",
        ["category_id", "department_id"],
        unique=True,
        postgresql_where=sa.text("is_active IS TRUE"),
    )
    op.create_index(
        "ix_cat_dept_map_single_primary",
        "category_department_mappings",
        ["category_id"],
        unique=True,
        postgresql_where=sa.text("is_active IS TRUE AND is_primary IS TRUE"),
    )
    op.create_index(
        "ix_cat_dept_map_lookup",
        "category_department_mappings",
        ["category_id", "is_active", "is_primary", "priority"],
        unique=False,
    )

    op.create_table(
        "policy_versions",
        sa.Column("id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("version", sa.String(length=64), nullable=False),
        sa.Column("configuration", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column("effective_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("created_by", sa.String(length=128), nullable=False),
        sa.Column("is_active", sa.Boolean(), server_default=sa.text("false"), nullable=False),
        sa.CheckConstraint("char_length(btrim(version)) > 0", name="version_nonempty"),
        sa.CheckConstraint("char_length(btrim(created_by)) > 0", name="created_by_nonempty"),
        sa.PrimaryKeyConstraint("id", name="pk_policy_versions"),
        sa.UniqueConstraint("version", name="uq_policy_versions_version"),
    )
    op.create_index(
        "ix_policy_versions_single_active",
        "policy_versions",
        ["is_active"],
        unique=True,
        postgresql_where=sa.text("is_active IS TRUE"),
    )

    op.create_table(
        "policy_decisions",
        sa.Column("decision_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("complaint_id", sa.String(length=16), nullable=True),
        sa.Column("policy_version", sa.String(length=64), nullable=False),
        sa.Column("category_code", sa.String(length=64), nullable=True),
        sa.Column("subcategory_code", sa.String(length=64), nullable=True),
        sa.Column("jurisdiction", sa.String(length=128), nullable=True),
        sa.Column("taluka", sa.String(length=128), nullable=True),
        sa.Column("confidence_input", sa.Float(), nullable=True),
        sa.Column("confidence_threshold", sa.Float(), nullable=False),
        sa.Column("sla_days", sa.Integer(), nullable=True),
        sa.Column(
            "department_candidates",
            postgresql.JSONB(astext_type=sa.Text()),
            server_default=sa.text("'[]'::jsonb"),
            nullable=False,
        ),
        sa.Column("selected_department", postgresql.JSONB(astext_type=sa.Text()), nullable=True),
        sa.Column("requires_human_review", sa.Boolean(), nullable=False),
        sa.Column("identity_hiding_required", sa.Boolean(), nullable=False),
        sa.Column("sensitive", sa.Boolean(), nullable=False),
        sa.Column("auto_resolution_allowed", sa.Boolean(), nullable=False),
        sa.Column(
            "permitted_actions",
            postgresql.JSONB(astext_type=sa.Text()),
            server_default=sa.text("'[]'::jsonb"),
            nullable=False,
        ),
        sa.Column(
            "blocked_actions",
            postgresql.JSONB(astext_type=sa.Text()),
            server_default=sa.text("'[]'::jsonb"),
            nullable=False,
        ),
        sa.Column(
            "decision_reasons",
            postgresql.JSONB(astext_type=sa.Text()),
            server_default=sa.text("'[]'::jsonb"),
            nullable=False,
        ),
        sa.Column("protected_identity_preview", sa.String(length=128), nullable=True),
        sa.Column("requested_by_actor_id", sa.String(length=128), nullable=False),
        sa.Column("requested_by_actor_type", sa.String(length=32), nullable=False),
        sa.Column("requested_by_component_id", sa.String(length=128), nullable=True),
        sa.Column("evaluated_by_component", sa.String(length=128), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint(
            "confidence_input IS NULL OR (confidence_input >= 0.0 AND confidence_input <= 1.0)",
            name="confidence_range",
        ),
        sa.CheckConstraint(
            "(NOT sensitive) OR "
            "(requires_human_review IS TRUE AND auto_resolution_allowed IS FALSE)",
            name="sensitive_guard",
        ),
        sa.CheckConstraint(
            "NOT (permitted_actions ? 'auto_reject_complaint')",
            name="never_auto_reject",
        ),
        sa.CheckConstraint(
            "char_length(btrim(requested_by_actor_id)) > 0",
            name="actor_id_nonempty",
        ),
        sa.CheckConstraint(
            "char_length(btrim(evaluated_by_component)) > 0",
            name="component_nonempty",
        ),
        sa.ForeignKeyConstraint(
            ["policy_version"],
            ["policy_versions.version"],
            name="fk_policy_decisions_policy_version",
            ondelete="RESTRICT",
        ),
        sa.PrimaryKeyConstraint("decision_id", name="pk_policy_decisions"),
    )
    op.create_index(
        "ix_policy_decisions_complaint_id",
        "policy_decisions",
        ["complaint_id"],
        unique=False,
    )
    op.create_index(
        "ix_policy_decisions_policy_version",
        "policy_decisions",
        ["policy_version"],
        unique=False,
    )
    op.create_index(
        "ix_policy_decisions_created_at",
        "policy_decisions",
        ["created_at"],
        unique=False,
    )

    op.execute(
        """
        CREATE OR REPLACE FUNCTION prevent_policy_decision_mutation()
        RETURNS trigger
        LANGUAGE plpgsql
        AS $$
        BEGIN
            RAISE EXCEPTION
                'policy_decisions records are immutable and cannot be modified or deleted';
        END;
        $$;
        """
    )
    op.execute(
        """
        CREATE TRIGGER trg_policy_decisions_immutable
        BEFORE UPDATE OR DELETE ON policy_decisions
        FOR EACH ROW
        EXECUTE FUNCTION prevent_policy_decision_mutation();
        """
    )

    # Seed baseline immutable policy version 2026.1.0 with safe defaults.
    now = datetime(2026, 12, 3, 0, 0, 0, tzinfo=UTC)
    initial_config = json.dumps(
        {
            "confidence_threshold": 0.75,
            "default_human_review": True,
            "never_auto_reject": True,
            "sensitive_requires_human_review": True,
        }
    )
    op.execute(
        sa.text(
            "INSERT INTO policy_versions "
            "(id, version, configuration, effective_at, created_at, created_by, is_active) "
            "VALUES (:id, :version, CAST(:cfg AS jsonb), :eff, :created, :by, true)"
        ).bindparams(
            id=uuid4(),
            version="2026.1.0",
            cfg=initial_config,
            eff=now,
            created=now,
            by="system:migration_0002",
        )
    )


def downgrade() -> None:
    """Drop Phase 4 tables and triggers while keeping Phase 1-3 rows intact."""
    op.execute("DROP TRIGGER IF EXISTS trg_policy_decisions_immutable ON policy_decisions")
    op.execute("DROP FUNCTION IF EXISTS prevent_policy_decision_mutation()")

    op.drop_index("ix_policy_decisions_created_at", table_name="policy_decisions")
    op.drop_index("ix_policy_decisions_policy_version", table_name="policy_decisions")
    op.drop_index("ix_policy_decisions_complaint_id", table_name="policy_decisions")
    op.drop_table("policy_decisions")

    op.drop_index("ix_policy_versions_single_active", table_name="policy_versions")
    op.drop_table("policy_versions")

    op.drop_index("ix_cat_dept_map_lookup", table_name="category_department_mappings")
    op.drop_index("ix_cat_dept_map_single_primary", table_name="category_department_mappings")
    op.drop_index("ix_cat_dept_map_active_unique", table_name="category_department_mappings")
    op.drop_table("category_department_mappings")

    op.drop_index("ix_departments_is_active", table_name="departments")
    op.drop_index("ix_departments_jurisdiction_taluka", table_name="departments")
    op.drop_table("departments")

    op.drop_index("ix_grievance_categories_active", table_name="grievance_categories")
    op.drop_index(
        "ix_grievance_categories_code_subcode_unique",
        table_name="grievance_categories",
    )
    op.drop_table("grievance_categories")

    op.alter_column(
        "complaints",
        "category_code",
        existing_type=sa.String(length=64),
        type_=sa.String(length=40),
        existing_nullable=False,
    )
    op.alter_column(
        "categories",
        "code",
        existing_type=sa.String(length=64),
        type_=sa.String(length=40),
        existing_nullable=False,
    )
