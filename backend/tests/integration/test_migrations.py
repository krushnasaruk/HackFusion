"""Alembic migration verification tests against a clean local PostgreSQL instance."""

from __future__ import annotations

import asyncio
from collections.abc import Iterator
from datetime import UTC, datetime
from pathlib import Path
from uuid import uuid4

import pytest
from alembic.config import Config
from pgserver.postgres_server import get_server
from sqlalchemy import inspect, text
from sqlalchemy.engine import Connection
from sqlalchemy.exc import DBAPIError
from sqlalchemy.ext.asyncio import create_async_engine

from alembic import command
from app.database.url import build_asyncpg_engine_config
from app.models.complaint import TEMPORARY_CATEGORY_CATALOGUE

pytestmark = pytest.mark.integration

BACKEND_DIR = Path(__file__).resolve().parents[2]


def _make_alembic_config(dsn: str) -> Config:
    cfg = Config(str(BACKEND_DIR / "alembic.ini"))
    cfg.set_main_option("script_location", str(BACKEND_DIR / "alembic"))
    cfg.set_main_option("sqlalchemy.url", dsn)
    return cfg


@pytest.fixture
def clean_pg_uri(tmp_path: Path) -> Iterator[str]:
    """Start an isolated clean PostgreSQL server for migration verification."""
    data_dir = tmp_path / "pg_migration_data"
    server = get_server(str(data_dir))
    try:
        yield server.get_uri()
    finally:
        server.cleanup()


async def test_alembic_upgrade_idempotent_schema_indexes_constraints_and_downgrade(
    clean_pg_uri: str,
) -> None:
    """Verify clean 0 -> head migration, Phase 3 & 4 schema, repeatability, and downgrade."""
    cfg = _make_alembic_config(clean_pg_uri)

    # Alembic's env.py runs asyncio.run() internally when no connection attribute is passed,
    # so invoke command.upgrade/downgrade in a worker thread to avoid nested loop conflict.
    await asyncio.to_thread(command.upgrade, cfg, "head")
    # Repeatability check: re-running upgrade head must be a safe no-op.
    await asyncio.to_thread(command.upgrade, cfg, "head")

    async_dsn, connect_args = build_asyncpg_engine_config(clean_pg_uri)
    engine = create_async_engine(async_dsn, connect_args=connect_args)
    try:
        async with engine.connect() as conn:

            def _inspect_schema(sync_conn: Connection) -> dict[str, set[str | None]]:
                insp = inspect(sync_conn)
                assert insp is not None
                tables: set[str | None] = set(insp.get_table_names())
                complaint_indexes = {idx["name"] for idx in insp.get_indexes("complaints")}
                complaint_uqs = {uq["name"] for uq in insp.get_unique_constraints("complaints")}
                complaint_fks = {fk["name"] for fk in insp.get_foreign_keys("complaints")}
                complaint_cks = {ck["name"] for ck in insp.get_check_constraints("complaints")}
                session_uqs = {
                    uq["name"] for uq in insp.get_unique_constraints("conversation_sessions")
                }
                session_indexes = {idx["name"] for idx in insp.get_indexes("conversation_sessions")}
                audit_indexes = {idx["name"] for idx in insp.get_indexes("audit_logs")}
                audit_cks = {ck["name"] for ck in insp.get_check_constraints("audit_logs")}
                gcat_cks = {ck["name"] for ck in insp.get_check_constraints("grievance_categories")}
                dept_uqs = {uq["name"] for uq in insp.get_unique_constraints("departments")}
                map_fks = {
                    fk["name"] for fk in insp.get_foreign_keys("category_department_mappings")
                }
                map_indexes = {
                    idx["name"] for idx in insp.get_indexes("category_department_mappings")
                }
                pdec_cks = {ck["name"] for ck in insp.get_check_constraints("policy_decisions")}
                return {
                    "tables": tables,
                    "complaint_indexes": complaint_indexes,
                    "complaint_uqs": complaint_uqs,
                    "complaint_fks": complaint_fks,
                    "complaint_cks": complaint_cks,
                    "session_uqs": session_uqs,
                    "session_indexes": session_indexes,
                    "audit_indexes": audit_indexes,
                    "audit_cks": audit_cks,
                    "gcat_cks": gcat_cks,
                    "dept_uqs": dept_uqs,
                    "map_fks": map_fks,
                    "map_indexes": map_indexes,
                    "pdec_cks": pdec_cks,
                }

            schema_info = await conn.run_sync(_inspect_schema)
            tables = schema_info["tables"]
            assert {
                "alembic_version",
                "categories",
                "complaints",
                "conversation_sessions",
                "audit_logs",
                "grievance_categories",
                "departments",
                "category_department_mappings",
                "policy_versions",
                "policy_decisions",
                "historical_imports",
                "historical_cases",
                "historical_case_embeddings",
                "complaint_embeddings",
                "incidents",
                "incident_complaints",
                "duplicate_candidates",
                "predictive_model_runs",
                "complaint_sla_predictions",
                "proactive_recommendations",
                "complaint_communications",
                "webhook_events",
                "notifications",
                "notification_preferences",
                "citizen_verification_challenges",
                "worker_heartbeats",
            }.issubset(tables)

            rec_cks = await conn.run_sync(
                lambda sc: {
                    ck["name"]
                    for ck in inspect(sc).get_check_constraints("proactive_recommendations")
                }
            )
            assert "ck_proactive_recommendations_human_auth_required" in rec_cks

            hist_emb_indexes = await conn.run_sync(
                lambda sc: {
                    idx["name"] for idx in inspect(sc).get_indexes("historical_case_embeddings")
                }
            )
            comp_emb_indexes = await conn.run_sync(
                lambda sc: {idx["name"] for idx in inspect(sc).get_indexes("complaint_embeddings")}
            )
            assert "ix_historical_case_embeddings_hnsw" in hist_emb_indexes
            assert "ix_complaint_embeddings_hnsw" in comp_emb_indexes
            pgv_ext = (
                await conn.execute(
                    text("SELECT extname FROM pg_extension WHERE extname = 'vector'")
                )
            ).scalar_one_or_none()
            assert pgv_ext == "vector"

            assert {
                "ix_complaints_idempotency_unique",
                "ix_complaints_channel_user_created",
                "ix_complaints_status",
                "ix_complaints_created_at",
            }.issubset(schema_info["complaint_indexes"])
            assert "uq_complaints_complaint_id" in schema_info["complaint_uqs"]
            assert "fk_complaints_category_code_categories" in schema_info["complaint_fks"]
            assert "ck_complaints_confirmed_true" in schema_info["complaint_cks"]
            assert "ck_complaints_valid_id_format" in schema_info["complaint_cks"]
            assert "uq_conversation_sessions_channel_user" in schema_info["session_uqs"]
            assert "ix_conversation_sessions_expires_at" in schema_info["session_indexes"]
            assert {
                "ix_audit_logs_entity",
                "ix_audit_logs_created_at",
            }.issubset(schema_info["audit_indexes"])
            assert "ck_audit_logs_ai_system_invariants" in schema_info["audit_cks"]
            assert "ck_grievance_categories_sensitive_safety" in schema_info["gcat_cks"]
            assert "uq_departments_department_code" in schema_info["dept_uqs"]
            assert {
                "fk_cat_dept_map_category_id",
                "fk_cat_dept_map_department_id",
            }.issubset(schema_info["map_fks"])
            assert {
                "ix_cat_dept_map_active_unique",
                "ix_cat_dept_map_single_primary",
            }.issubset(schema_info["map_indexes"])
            assert {
                "ck_policy_decisions_sensitive_guard",
                "ck_policy_decisions_never_auto_reject",
            }.issubset(schema_info["pdec_cks"])

            # Seeded temporary categories remain intact and Phase 4 categories start empty.
            seeded_rows = (
                (
                    await conn.execute(
                        text("SELECT code FROM categories ORDER BY sort_order ASC, code ASC")
                    )
                )
                .scalars()
                .all()
            )
            assert list(seeded_rows) == [cat.code for cat in TEMPORARY_CATEGORY_CATALOGUE]
            master_count = (
                await conn.execute(text("SELECT COUNT(*) FROM grievance_categories"))
            ).scalar_one()
            assert master_count == 0

            active_policy = (
                await conn.execute(
                    text("SELECT version FROM policy_versions WHERE is_active IS TRUE")
                )
            ).scalar_one()
            assert active_policy == "2026.1.0"

            # Immutable UPDATE/DELETE and BEFORE TRUNCATE triggers guard audit_logs & policy.
            trigs = {
                row[0]
                for row in (
                    await conn.execute(
                        text(
                            "SELECT tgname FROM pg_trigger "
                            "WHERE NOT tgisinternal AND tgname IN ("
                            "'trg_audit_logs_immutable', 'trg_policy_decisions_immutable', "
                            "'trg_audit_logs_no_truncate', 'trg_policy_decisions_no_truncate'"
                            ")"
                        )
                    )
                ).all()
            }
            assert trigs == {
                "trg_audit_logs_immutable",
                "trg_policy_decisions_immutable",
                "trg_audit_logs_no_truncate",
                "trg_policy_decisions_no_truncate",
            }
            double_cks = (
                (
                    await conn.execute(
                        text(
                            "SELECT conname FROM pg_constraint "
                            "WHERE conname LIKE 'ck\\_%\\_ck\\_%' ESCAPE '\\'"
                        )
                    )
                )
                .scalars()
                .all()
            )
            assert list(double_cks) == []
    finally:
        await engine.dispose()

    # Verify TRUNCATE TABLE audit_logs / policy_decisions is rejected by PostgreSQL.
    engine_trunc = create_async_engine(async_dsn, connect_args=connect_args)
    try:
        async with engine_trunc.begin() as conn_t:
            with pytest.raises(DBAPIError, match="immutable"):
                await conn_t.execute(text("TRUNCATE TABLE audit_logs"))
        async with engine_trunc.begin() as conn_t2:
            with pytest.raises(DBAPIError, match="immutable"):
                await conn_t2.execute(text("TRUNCATE TABLE policy_decisions"))
    finally:
        await engine_trunc.dispose()

    # Verify downgrade to base removes tables cleanly, then re-upgrade to head works.
    await asyncio.to_thread(command.downgrade, cfg, "base")
    engine2 = create_async_engine(async_dsn, connect_args=connect_args)
    try:
        async with engine2.connect() as conn:

            def _get_table_names(sync_conn: Connection) -> set[str]:
                insp = inspect(sync_conn)
                assert insp is not None
                return set(insp.get_table_names())

            remaining = await conn.run_sync(_get_table_names)
            assert remaining == {"alembic_version"}
    finally:
        await engine2.dispose()

    await asyncio.to_thread(command.upgrade, cfg, "head")


async def test_phase4_migration_preserves_existing_complaints(clean_pg_uri: str) -> None:
    """Verify upgrading 0001 -> 0002 preserves existing Phase 2/3 complaint records."""
    cfg = _make_alembic_config(clean_pg_uri)
    await asyncio.to_thread(command.upgrade, cfg, "0001_initial_schema")

    async_dsn, connect_args = build_asyncpg_engine_config(clean_pg_uri)
    engine = create_async_engine(async_dsn, connect_args=connect_args)
    now = datetime(2026, 12, 3, 12, 0, 0, tzinfo=UTC)
    try:
        async with engine.begin() as conn:
            await conn.execute(
                text(
                    "INSERT INTO complaints ("
                    "id, complaint_id, channel, channel_user_key, channel_identity_verified, "
                    "language, category_code, category_label, description, location, urgency, "
                    "status, confirmed_by_submitter, created_at, updated_at"
                    ") VALUES ("
                    ":id, 'HF-2026-23456789', 'telegram', 'stu-legacy', false, "
                    "'en', 'hostel_dining', 'Hostel & Dining', 'Pre-migration complaint text.', "
                    "'Block A', 'normal', 'awaiting_review', true, :now, :now)"
                ),
                {"id": uuid4(), "now": now},
            )
    finally:
        await engine.dispose()

    await asyncio.to_thread(command.upgrade, cfg, "0002_phase4_master_data")

    engine2 = create_async_engine(async_dsn, connect_args=connect_args)
    try:
        async with engine2.connect() as conn:
            row = (
                await conn.execute(
                    text(
                        "SELECT complaint_id, category_code, description "
                        "FROM complaints WHERE complaint_id = 'HF-2026-23456789'"
                    )
                )
            ).one()
            assert row[0] == "HF-2026-23456789"
            assert row[1] == "hostel_dining"
            assert row[2] == "Pre-migration complaint text."
    finally:
        await engine2.dispose()
