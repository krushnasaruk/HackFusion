"""Additive Phase 6 migration for historical memory, pgvector embeddings, and incidents.

Revision ID: 0004_phase6_pgvector_incidents
Revises: 0003_phase5_clarification
Create Date: 2026-12-03 21:45:00+00:00
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from pgvector.sqlalchemy import Vector
from sqlalchemy.dialects import postgresql

from alembic import op

revision: str = "0004_phase6_pgvector_incidents"
down_revision: str | Sequence[str] | None = "0003_phase5_clarification"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

PGVECTOR_DIMENSIONS = 384


def upgrade() -> None:
    """Enable pgvector extension and create additive Phase 6 tables and HNSW indexes."""
    op.execute("CREATE EXTENSION IF NOT EXISTS vector")

    op.create_table(
        "historical_imports",
        sa.Column("id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("source_version", sa.String(length=64), nullable=False),
        sa.Column("source_type", sa.String(length=64), nullable=False),
        sa.Column("filename", sa.String(length=255), nullable=True),
        sa.Column("checksum_sha256", sa.String(length=64), nullable=False),
        sa.Column("total_rows", sa.Integer(), nullable=False),
        sa.Column("inserted_rows", sa.Integer(), nullable=False),
        sa.Column("updated_rows", sa.Integer(), nullable=False),
        sa.Column("skipped_rows", sa.Integer(), nullable=False),
        sa.Column("update_strategy", sa.String(length=32), nullable=False),
        sa.Column("imported_by", sa.String(length=128), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.CheckConstraint("total_rows >= 0", name="ck_historical_imports_total_rows_nonneg"),
        sa.CheckConstraint("inserted_rows >= 0", name="ck_historical_imports_inserted_rows_nonneg"),
        sa.CheckConstraint("updated_rows >= 0", name="ck_historical_imports_updated_rows_nonneg"),
        sa.CheckConstraint("skipped_rows >= 0", name="ck_historical_imports_skipped_rows_nonneg"),
        sa.CheckConstraint(
            "update_strategy IN ('preserve_existing', 'overwrite')",
            name="ck_historical_imports_valid_strategy",
        ),
        sa.PrimaryKeyConstraint("id", name="pk_historical_imports"),
        sa.UniqueConstraint("source_version", name="uq_historical_imports_source_version"),
    )

    op.create_table(
        "historical_cases",
        sa.Column("id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("historical_case_id", sa.String(length=64), nullable=False),
        sa.Column("category_code", sa.String(length=64), nullable=False),
        sa.Column("subcategory_code", sa.String(length=64), nullable=True),
        sa.Column("description", sa.Text(), nullable=False),
        sa.Column("summary", sa.String(length=500), nullable=False),
        sa.Column("locality", sa.String(length=160), nullable=True),
        sa.Column("landmark", sa.String(length=160), nullable=True),
        sa.Column("jurisdiction", sa.String(length=128), nullable=False),
        sa.Column("taluka", sa.String(length=128), nullable=True),
        sa.Column("reported_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("resolved_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("resolution_status", sa.String(length=32), nullable=False),
        sa.Column("resolution_summary", sa.Text(), nullable=True),
        sa.Column("department_code", sa.String(length=64), nullable=True),
        sa.Column("is_sensitive", sa.Boolean(), server_default=sa.text("false"), nullable=False),
        sa.Column("source_type", sa.String(length=64), nullable=False),
        sa.Column("is_synthetic", sa.Boolean(), server_default=sa.text("true"), nullable=False),
        sa.Column("source_version", sa.String(length=64), nullable=False),
        sa.Column("raw_record", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column("content_hash", sa.String(length=64), nullable=False),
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
            "char_length(btrim(historical_case_id)) > 0",
            name="ck_historical_cases_case_id_nonempty",
        ),
        sa.CheckConstraint(
            "resolution_status IN ('resolved', 'pending', 'closed')",
            name="ck_historical_cases_valid_resolution_status",
        ),
        sa.CheckConstraint(
            "resolved_at IS NULL OR resolved_at >= reported_at",
            name="ck_historical_cases_resolved_after_reported",
        ),
        sa.PrimaryKeyConstraint("id", name="pk_historical_cases"),
        sa.UniqueConstraint("historical_case_id", name="uq_historical_cases_case_id"),
    )
    op.create_index(
        "ix_historical_cases_cat_jurisdiction",
        "historical_cases",
        ["category_code", "jurisdiction"],
    )
    op.create_index("ix_historical_cases_locality", "historical_cases", ["locality"])
    op.create_index("ix_historical_cases_reported_at", "historical_cases", ["reported_at"])
    op.create_index("ix_historical_cases_status", "historical_cases", ["resolution_status"])

    op.create_table(
        "historical_case_embeddings",
        sa.Column("id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("historical_case_id", sa.String(length=64), nullable=False),
        sa.Column("embedding", Vector(PGVECTOR_DIMENSIONS), nullable=False),
        sa.Column("embedding_model", sa.String(length=128), nullable=False),
        sa.Column("embedding_dimensions", sa.Integer(), nullable=False),
        sa.Column("content_hash", sa.String(length=64), nullable=False),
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
            f"embedding_dimensions = {PGVECTOR_DIMENSIONS}",
            name="ck_historical_case_embeddings_valid_dimensions",
        ),
        sa.ForeignKeyConstraint(
            ["historical_case_id"],
            ["historical_cases.historical_case_id"],
            name="fk_hist_emb_case_id",
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name="pk_historical_case_embeddings"),
        sa.UniqueConstraint("historical_case_id", name="uq_hist_case_emb_case_id"),
    )
    op.create_index(
        "ix_historical_case_embeddings_hnsw",
        "historical_case_embeddings",
        ["embedding"],
        postgresql_using="hnsw",
        postgresql_ops={"embedding": "vector_cosine_ops"},
    )

    op.create_table(
        "complaint_embeddings",
        sa.Column("id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("complaint_id", sa.String(length=16), nullable=False),
        sa.Column("embedding", Vector(PGVECTOR_DIMENSIONS), nullable=False),
        sa.Column("embedding_model", sa.String(length=128), nullable=False),
        sa.Column("embedding_dimensions", sa.Integer(), nullable=False),
        sa.Column("content_hash", sa.String(length=64), nullable=False),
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
            f"embedding_dimensions = {PGVECTOR_DIMENSIONS}",
            name="ck_complaint_embeddings_valid_dimensions",
        ),
        sa.ForeignKeyConstraint(
            ["complaint_id"],
            ["complaints.complaint_id"],
            name="fk_comp_emb_complaint_id",
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name="pk_complaint_embeddings"),
        sa.UniqueConstraint("complaint_id", name="uq_comp_emb_complaint_id"),
    )
    op.create_index(
        "ix_complaint_embeddings_hnsw",
        "complaint_embeddings",
        ["embedding"],
        postgresql_using="hnsw",
        postgresql_ops={"embedding": "vector_cosine_ops"},
    )

    op.create_table(
        "incidents",
        sa.Column("incident_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("incident_reference", sa.String(length=32), nullable=False),
        sa.Column("title", sa.String(length=255), nullable=False),
        sa.Column("category_code", sa.String(length=64), nullable=False),
        sa.Column("subcategory_code", sa.String(length=64), nullable=True),
        sa.Column("jurisdiction", sa.String(length=128), nullable=False),
        sa.Column("taluka", sa.String(length=128), nullable=True),
        sa.Column("locality", sa.String(length=160), nullable=True),
        sa.Column("status", sa.String(length=32), server_default=sa.text("'open'"), nullable=False),
        sa.Column("first_reported_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("last_reported_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column(
            "complaint_count",
            sa.Integer(),
            server_default=sa.text("0"),
            nullable=False,
        ),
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
            "status IN ('open', 'monitoring', 'resolved', 'closed')",
            name="ck_incidents_valid_status",
        ),
        sa.CheckConstraint("complaint_count >= 0", name="ck_incidents_complaint_count_nonneg"),
        sa.CheckConstraint(
            "last_reported_at >= first_reported_at",
            name="ck_incidents_reported_window_valid",
        ),
        sa.PrimaryKeyConstraint("incident_id", name="pk_incidents"),
        sa.UniqueConstraint("incident_reference", name="uq_incidents_reference"),
    )
    op.create_index("ix_incidents_cat_jurisdiction", "incidents", ["category_code", "jurisdiction"])
    op.create_index("ix_incidents_status", "incidents", ["status"])
    op.create_index("ix_incidents_locality", "incidents", ["locality"])

    op.create_table(
        "incident_complaints",
        sa.Column("id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("incident_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("complaint_id", sa.String(length=16), nullable=False),
        sa.Column("relationship_type", sa.String(length=32), nullable=False),
        sa.Column("similarity_score", sa.Float(), nullable=True),
        sa.Column(
            "similarity_signals",
            postgresql.JSONB(astext_type=sa.Text()),
            server_default=sa.text("'{}'::jsonb"),
            nullable=False,
        ),
        sa.Column("linking_reason", sa.Text(), nullable=False),
        sa.Column("linked_by_actor", sa.String(length=128), nullable=False),
        sa.Column(
            "linked_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.CheckConstraint(
            "relationship_type IN ('primary', 'duplicate', 'related')",
            name="ck_incident_complaints_valid_relationship_type",
        ),
        sa.CheckConstraint(
            "similarity_score IS NULL OR (similarity_score >= 0.0 AND similarity_score <= 1.0)",
            name="ck_incident_complaints_valid_similarity_score",
        ),
        sa.ForeignKeyConstraint(
            ["complaint_id"],
            ["complaints.complaint_id"],
            name="fk_inc_comp_complaint_id",
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["incident_id"],
            ["incidents.incident_id"],
            name="fk_inc_comp_incident_id",
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name="pk_incident_complaints"),
        sa.UniqueConstraint("incident_id", "complaint_id", name="uq_incident_complaints_pair"),
    )
    op.create_index(
        "ix_incident_complaints_complaint_id",
        "incident_complaints",
        ["complaint_id"],
    )

    op.create_table(
        "duplicate_candidates",
        sa.Column("id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("complaint_id", sa.String(length=16), nullable=False),
        sa.Column("candidate_complaint_id", sa.String(length=16), nullable=False),
        sa.Column("candidate_incident_id", postgresql.UUID(as_uuid=True), nullable=True),
        sa.Column("outcome", sa.String(length=32), nullable=False),
        sa.Column("candidate_score", sa.Float(), nullable=False),
        sa.Column(
            "signals",
            postgresql.JSONB(astext_type=sa.Text()),
            server_default=sa.text("'{}'::jsonb"),
            nullable=False,
        ),
        sa.Column("explanation", sa.Text(), nullable=False),
        sa.Column("detected_by_actor", sa.String(length=128), nullable=False),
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
            "complaint_id <> candidate_complaint_id",
            name="ck_duplicate_candidates_distinct_complaints",
        ),
        sa.CheckConstraint(
            "outcome IN ("
            "'likely_duplicate', 'related_incident', 'similar_but_distinct', "
            "'insufficient_evidence'"
            ")",
            name="ck_duplicate_candidates_valid_outcome",
        ),
        sa.CheckConstraint(
            "candidate_score >= 0.0 AND candidate_score <= 1.0",
            name="ck_duplicate_candidates_valid_candidate_score",
        ),
        sa.ForeignKeyConstraint(
            ["candidate_complaint_id"],
            ["complaints.complaint_id"],
            name="fk_dup_cand_candidate_id",
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["candidate_incident_id"],
            ["incidents.incident_id"],
            name="fk_dup_cand_incident_id",
            ondelete="SET NULL",
        ),
        sa.ForeignKeyConstraint(
            ["complaint_id"],
            ["complaints.complaint_id"],
            name="fk_dup_cand_complaint_id",
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name="pk_duplicate_candidates"),
        sa.UniqueConstraint(
            "complaint_id",
            "candidate_complaint_id",
            name="uq_duplicate_candidates_pair",
        ),
    )
    op.create_index(
        "ix_duplicate_candidates_complaint_id",
        "duplicate_candidates",
        ["complaint_id"],
    )


def downgrade() -> None:
    """Cleanly remove Phase 6 tables, HNSW indexes, and pgvector extension."""
    op.drop_index("ix_duplicate_candidates_complaint_id", table_name="duplicate_candidates")
    op.drop_table("duplicate_candidates")

    op.drop_index("ix_incident_complaints_complaint_id", table_name="incident_complaints")
    op.drop_table("incident_complaints")

    op.drop_index("ix_incidents_locality", table_name="incidents")
    op.drop_index("ix_incidents_status", table_name="incidents")
    op.drop_index("ix_incidents_cat_jurisdiction", table_name="incidents")
    op.drop_table("incidents")

    op.drop_index("ix_complaint_embeddings_hnsw", table_name="complaint_embeddings")
    op.drop_table("complaint_embeddings")

    op.drop_index("ix_historical_case_embeddings_hnsw", table_name="historical_case_embeddings")
    op.drop_table("historical_case_embeddings")

    op.drop_index("ix_historical_cases_status", table_name="historical_cases")
    op.drop_index("ix_historical_cases_reported_at", table_name="historical_cases")
    op.drop_index("ix_historical_cases_locality", table_name="historical_cases")
    op.drop_index("ix_historical_cases_cat_jurisdiction", table_name="historical_cases")
    op.drop_table("historical_cases")

    op.drop_table("historical_imports")
    op.execute("DROP EXTENSION IF EXISTS vector")
