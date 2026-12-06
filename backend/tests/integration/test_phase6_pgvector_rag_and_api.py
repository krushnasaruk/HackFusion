"""PostgreSQL + pgvector HNSW integration tests for Phase 6 RAG, duplicates, and incidents."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator, Iterator
from pathlib import Path
from typing import Any

import pytest
from alembic.config import Config
from fastapi.testclient import TestClient
from pgserver.postgres_server import get_server
from sqlalchemy import text
from sqlalchemy.ext.asyncio import create_async_engine

from alembic import command
from app.api.container import build_default_container
from app.core.config import Settings
from app.core.errors import ConflictError
from app.core.security import ActorContext
from app.database.url import build_asyncpg_engine_config
from app.main import create_app
from app.models.enums import Role
from app.models.historical import IncidentRelationshipType
from app.schemas.historical import IncidentLinkComplaintRequest
from tests.conftest import StubAuthVerifier

pytestmark = pytest.mark.integration

BACKEND_DIR = Path(__file__).resolve().parents[2]
REPO_ROOT = BACKEND_DIR.parent
DATASET_PATH = REPO_ROOT / "datasets" / "mock_grievance_history.csv"

PHASE6_DEPTS_CSV = "\n".join(
    [
        "department_code,department_name,description,jurisdiction,taluka,is_active,"
        "contact_channel_metadata,mock_webhook_endpoint",
        "dept_hostel,Hostel Welfare Directorate,Hostel maintenance office,"
        'Synthetic Campus Zone,Taluka Alpha,true,"{}",mock://webhooks/hostel',
        "dept_icc,Internal Complaints Committee,Confidential safety committee,"
        'Synthetic Campus Zone,Taluka Alpha,true,"{}",mock://webhooks/icc',
    ]
)

PHASE6_CATS_CSV = "\n".join(
    [
        "category_code,category_name,subcategory_code,subcategory_name,department_code,"
        "secondary_department_codes,default_assignee,priority,is_primary,is_sensitive,"
        "requires_identity_hiding,requires_human_review,auto_resolution_allowed,"
        "default_sla_days,is_active,description",
        "hostel_maintenance,Hostel Maintenance,water_supply,Water Coolers & Plumbing,"
        "dept_hostel,,warden_b,10,true,false,false,false,true,3,true,"
        "Synthetic water and hostel maintenance",
        "campus_safety,Campus Safety & Conduct,harassment_report,Harassment & Ragging,"
        "dept_icc,,icc_chair_hidden,1,true,true,true,true,false,1,true,"
        "Confidential safety grievance category",
    ]
)


def _migrate_head(pg_uri: str) -> None:
    cfg = Config(str(BACKEND_DIR / "alembic.ini"))
    cfg.set_main_option("script_location", str(BACKEND_DIR / "alembic"))
    cfg.set_main_option("sqlalchemy.url", pg_uri)
    command.upgrade(cfg, "head")


def _assert_no_raw_vectors(payload: Any) -> None:
    """Recursively verify no float vector array (>=16 floats) leaks in HTTP payloads."""
    if isinstance(payload, dict):
        for val in payload.values():
            _assert_no_raw_vectors(val)
    elif isinstance(payload, list):
        if len(payload) >= 16 and all(isinstance(x, (int, float)) for x in payload):
            raise AssertionError("Raw embedding vector leaked in HTTP JSON response.")
        for item in payload:
            _assert_no_raw_vectors(item)


@pytest.fixture(scope="module")
def pg_phase6_uri(tmp_path_factory: pytest.TempPathFactory) -> Iterator[str]:
    """Isolated migrated local PostgreSQL 16 + pgvector 0.6.2 cluster for Phase 6."""
    data_dir = tmp_path_factory.mktemp("pg_phase6")
    server = get_server(str(data_dir))
    uri = server.get_uri()
    _migrate_head(uri)
    try:
        yield uri
    finally:
        server.cleanup()


@pytest.fixture
async def pg_phase6_settings(pg_phase6_uri: str) -> AsyncIterator[Settings]:
    """Isolated Settings bound to local pgvector PostgreSQL with table cleanup per test."""
    settings = Settings.for_testing(
        database_url=pg_phase6_uri,
        persistence_backend="postgres",
        database_pool_size=5,
        database_max_overflow=5,
        embedding_provider="mock",
        embedding_dimensions=384,
        ai_provider="mock",
        observability_enabled=True,
    )
    yield settings
    dsn, args = build_asyncpg_engine_config(pg_phase6_uri)
    engine = create_async_engine(dsn, connect_args=args)
    try:
        async with engine.begin() as conn:
            from tests.integration.pg_reset import reset_tables_for_test

            await reset_tables_for_test(
                conn,
                "TRUNCATE TABLE duplicate_candidates, incident_complaints, incidents, "
                "complaint_embeddings, historical_case_embeddings, historical_cases, "
                "historical_imports, policy_decisions, category_department_mappings, "
                "grievance_categories, departments, complaints, conversation_sessions, "
                "audit_logs CASCADE",
            )
    finally:
        await engine.dispose()


def _make_verifier() -> StubAuthVerifier:
    return StubAuthVerifier(
        {
            "student-tok": ActorContext(actor_id="stu-6001", role=Role.STUDENT),
            "student2-tok": ActorContext(actor_id="stu-6002", role=Role.STUDENT),
            "officer-tok": ActorContext(actor_id="off-601", role=Role.OFFICER),
            "supervisor-tok": ActorContext(actor_id="sup-601", role=Role.SUPERVISOR),
            "admin-tok": ActorContext(actor_id="adm-601", role=Role.ADMIN),
            "ai-tok": ActorContext(actor_id="ai-service-acct", role=Role.AI_SYSTEM),
        }
    )


async def test_phase6_pgvector_800_import_rag_rbac_and_ai_triage(
    pg_phase6_settings: Settings,
    pg_phase6_uri: str,
) -> None:
    """Verify real 800-row dataset import into pgvector HNSW, RAG search, RBAC, and triage."""
    container = build_default_container(pg_phase6_settings)
    object.__setattr__(container, "auth_verifier", _make_verifier())
    app = create_app(settings=pg_phase6_settings, container=container)
    csv_text = DATASET_PATH.read_text(encoding="utf-8")

    with TestClient(app) as client:
        # 1. Seed master data for AI triage / sensitive policy checks
        assert (
            client.post(
                "/api/v1/admin/master-data/import",
                headers={"Authorization": "Bearer admin-tok"},
                json={
                    "departments_csv": PHASE6_DEPTS_CSV,
                    "categories_csv": PHASE6_CATS_CSV,
                    "source_version": "v6-master",
                },
            ).status_code
            == 200
        )

        # 2. Enforce strict unauthenticated 401 and student/officer/ai_system RBAC 403
        assert client.get("/api/v1/historical/cases").status_code == 401
        for stu_url, method, body in (
            ("/api/v1/historical/cases", "GET", None),
            ("/api/v1/historical/search", "POST", {"query_text": "water leak"}),
            ("/api/v1/admin/historical/imports", "GET", None),
            ("/api/v1/admin/embeddings/status", "GET", None),
            ("/api/v1/incidents", "GET", None),
        ):
            r = (
                client.get(stu_url, headers={"Authorization": "Bearer student-tok"})
                if method == "GET"
                else client.post(
                    stu_url, headers={"Authorization": "Bearer student-tok"}, json=body
                )
            )
            assert r.status_code == 403, f"Student unexpectedly accessed {stu_url}"

        assert (
            client.post(
                "/api/v1/admin/historical/validate",
                headers={"Authorization": "Bearer officer-tok"},
                json={"csv_content": csv_text, "source_version": "v6-test"},
            ).status_code
            == 403
        )
        assert (
            client.post(
                "/api/v1/admin/embeddings/rebuild",
                headers={"Authorization": "Bearer officer-tok"},
                json={"target": "all"},
            ).status_code
            == 403
        )

        # 3. Admin dry-run validate + import 800-row mock_grievance_history.csv with pgvector
        dry = client.post(
            "/api/v1/admin/historical/validate",
            headers={"Authorization": "Bearer admin-tok"},
            json={
                "csv_content": csv_text,
                "source_version": "mock-800-v1",
                "filename": "mock_grievance_history.csv",
            },
        )
        assert dry.status_code == 200
        assert dry.json()["valid"] is True
        assert dry.json()["inserted_rows"] == 800

        imp = client.post(
            "/api/v1/admin/historical/import",
            headers={"Authorization": "Bearer admin-tok"},
            json={
                "csv_content": csv_text,
                "source_version": "mock-800-v1",
                "filename": "mock_grievance_history.csv",
            },
        )
        assert imp.status_code == 200, imp.text
        imp_data = imp.json()
        assert imp_data["valid"] is True
        assert imp_data["inserted_rows"] == 800
        assert imp_data["embeddings_generated"] == 800

        # Check database directly for 800 pgvector rows (vector_dims = 384)
        dsn, args = build_asyncpg_engine_config(pg_phase6_uri)
        engine = create_async_engine(dsn, connect_args=args)
        try:
            async with engine.connect() as conn:
                case_cnt = await conn.scalar(text("SELECT COUNT(*) FROM historical_cases"))
                emb_cnt = await conn.scalar(text("SELECT COUNT(*) FROM historical_case_embeddings"))
                dims = await conn.scalar(
                    text("SELECT vector_dims(embedding) FROM historical_case_embeddings LIMIT 1")
                )
                assert case_cnt == 800
                assert emb_cnt == 800
                assert dims == 384
        finally:
            await engine.dispose()

        # 4. Admin embedding status & incremental rebuild check (reuses all 800 cleanly)
        emb_status = client.get(
            "/api/v1/admin/embeddings/status",
            headers={"Authorization": "Bearer admin-tok"},
        )
        assert emb_status.status_code == 200
        assert emb_status.json()["historical_cases_embedded"] == 800
        assert emb_status.json()["schema_dimensions"] == 384

        rebuild = client.post(
            "/api/v1/admin/embeddings/rebuild",
            headers={"Authorization": "Bearer admin-tok"},
            json={"target": "historical", "force_rebuild": False},
        )
        assert rebuild.status_code == 200
        assert rebuild.json()["reused_count"] == 800
        assert rebuild.json()["rebuilt_count"] == 0

        # 5. Officer pgvector RAG search & compare (Scenario 4: historical resolution precedent)
        search_res = client.post(
            "/api/v1/historical/search",
            headers={"Authorization": "Bearer officer-tok"},
            json={
                "query_text": "Drinking water cooler broken at Hostel Block B",
                "category_code": "synthetic_water_supply",
                "locality": "Hostel Block B",
                "jurisdiction": "Synthetic Campus Zone",
                "top_k": 5,
            },
        )
        assert search_res.status_code == 200, search_res.text
        s_data = search_res.json()
        _assert_no_raw_vectors(s_data)
        assert s_data["result_count"] >= 1
        assert s_data["evidence_summary"]["source_case_ids"]
        assert "does not guarantee" in s_data["evidence_summary"]["disclaimer"].lower()

        cmp_res = client.post(
            "/api/v1/historical/compare",
            headers={"Authorization": "Bearer officer-tok"},
            json={
                "historical_case_id": "HIST-0001",
                "query_text": "Water valve joint leaking outside Drinking Water Bay",
                "category_code": "synthetic_water_supply",
                "locality": "Hostel Block B",
                "jurisdiction": "Synthetic Campus Zone",
            },
        )
        assert cmp_res.status_code == 200
        assert cmp_res.json()["semantic_similarity"] > 0.5

        # 6. Scenario 5 & AI Triage Integration Privacy:
        # Student does NOT see internal historical evidence; Officer DOES see masked historical
        # context while authoritative sensitive PolicyDecision remains mandatory human review.
        harass_payload = {
            "message": "I faced harassment near block B yesterday",
            "jurisdiction": "Synthetic Campus Zone",
        }
        stu_triage = client.post(
            "/api/v1/ai/triage",
            headers={"Authorization": "Bearer student-tok"},
            json=harass_payload,
        )
        assert stu_triage.status_code == 200
        assert stu_triage.json()["historical_evidence"] is None
        assert stu_triage.json()["policy_decision"]["requires_human_review"] is True
        assert stu_triage.json()["policy_decision"]["identity_hiding_required"] is True

        off_triage = client.post(
            "/api/v1/ai/triage",
            headers={"Authorization": "Bearer officer-tok"},
            json=harass_payload,
        )
        assert off_triage.status_code == 200
        _assert_no_raw_vectors(off_triage.json())
        off_ev = off_triage.json()["historical_evidence"]
        assert off_ev is not None
        assert off_triage.json()["policy_decision"]["requires_human_review"] is True
        assert off_triage.json()["policy_decision"]["auto_resolution_allowed"] is False


async def test_phase6_duplicate_detection_concurrent_incidents_and_preservation(
    pg_phase6_settings: Settings,
    pg_phase6_uri: str,
) -> None:
    """Verify pgvector duplicate check, Scenarios 1-3 & 6, concurrent locking, and unlink safety."""
    container = build_default_container(pg_phase6_settings)
    object.__setattr__(container, "auth_verifier", _make_verifier())
    app = create_app(settings=pg_phase6_settings, container=container)

    with TestClient(app) as client:
        # Submit 4 complaints via standard /api/v1/complaints (no modification to Phase 1-4 intake)
        c1_id = client.post(
            "/api/v1/complaints",
            headers={"Authorization": "Bearer student-tok"},
            json={
                "originating_channel": "web",
                "channel_user_ref": "stu-6001",
                "language": "en",
                "category_code": "hostel_maintenance",
                "description": "Drinking water cooler in Hostel Block B is leaking continuously.",
                "location": "Hostel Block B, Drinking Water Bay",
                "urgency": "high",
                "confirmed_by_submitter": True,
                "idempotency_key": "p6-c1",
            },
        ).json()["complaint_id"]
        c2_id = client.post(
            "/api/v1/complaints",
            headers={"Authorization": "Bearer student2-tok"},
            json={
                "originating_channel": "web",
                "channel_user_ref": "stu-6002",
                "language": "en",
                "category_code": "hostel_maintenance",
                "description": "Drinking water cooler tap leaking nonstop at Hostel Block B.",
                "location": "Hostel Block B, Drinking Water Bay",
                "urgency": "high",
                "confirmed_by_submitter": True,
                "idempotency_key": "p6-c2",
            },
        ).json()["complaint_id"]
        c_diff_loc = client.post(
            "/api/v1/complaints",
            headers={"Authorization": "Bearer officer-tok"},
            json={
                "originating_channel": "api",
                "channel_user_ref": "off-601",
                "language": "en",
                "category_code": "hostel_maintenance",
                "description": "Drinking water cooler tap leaking nonstop at block.",
                "location": "Hostel Block A, South Corridor",
                "urgency": "normal",
                "confirmed_by_submitter": True,
                "idempotency_key": "p6-c3",
            },
        ).json()["complaint_id"]
        c_decoy = client.post(
            "/api/v1/complaints",
            headers={"Authorization": "Bearer officer-tok"},
            json={
                "originating_channel": "api",
                "channel_user_ref": "off-601",
                "language": "en",
                "category_code": "hostel_maintenance",
                "description": "Water seeping onto exposed electrical switchboard wiring sparking.",
                "location": "Hostel Block B, Drinking Water Bay",
                "urgency": "urgent",
                "confirmed_by_submitter": True,
                "idempotency_key": "p6-c4",
            },
        ).json()["complaint_id"]

        # Student forbidden from duplicate check or incident endpoints
        assert (
            client.post(
                f"/api/v1/complaints/{c1_id}/duplicate-check",
                headers={"Authorization": "Bearer student-tok"},
            ).status_code
            == 403
        )
        assert (
            client.get(
                f"/api/v1/complaints/{c1_id}/related",
                headers={"Authorization": "Bearer student-tok"},
            ).status_code
            == 403
        )

        # Officer triggers duplicate check using live pgvector complaint_embeddings
        dup_res = client.post(
            f"/api/v1/complaints/{c1_id}/duplicate-check",
            headers={"Authorization": "Bearer officer-tok"},
            json={"jurisdiction": "Synthetic Campus Zone"},
        )
        assert dup_res.status_code == 200, dup_res.text
        dup_json = dup_res.json()
        _assert_no_raw_vectors(dup_json)
        assert dup_json["auto_merged_or_rejected"] is False
        by_cid = {c["candidate_complaint_id"]: c for c in dup_json["candidates"]}
        assert by_cid[c2_id]["outcome"] == "likely_duplicate"
        assert by_cid[c_diff_loc]["outcome"] == "similar_but_distinct"
        assert by_cid[c_decoy]["outcome"] == "similar_but_distinct"

        # Persisted candidates remain retrievable via GET /related
        rel_res = client.get(
            f"/api/v1/complaints/{c1_id}/related",
            headers={"Authorization": "Bearer officer-tok"},
        )
        assert rel_res.status_code == 200
        assert len(rel_res.json()["candidates"]) == 3

        # Officer creates incident with c1_id
        inc_create = client.post(
            "/api/v1/incidents",
            headers={"Authorization": "Bearer officer-tok"},
            json={
                "title": "Hostel Block B Drinking Water Cooler Leak",
                "category_code": "hostel_maintenance",
                "jurisdiction": "Synthetic Campus Zone",
                "locality": "Hostel Block B, Drinking Water Bay",
                "initial_complaint_id": c1_id,
            },
        )
        assert inc_create.status_code == 201, inc_create.text
        inc_id = inc_create.json()["incident_id"]
        assert inc_create.json()["complaint_count"] == 1

        # Duplicate manual link returns 409; linking c2_id succeeds and brings count to 2
        dup_link_http = client.post(
            f"/api/v1/incidents/{inc_id}/complaints",
            headers={"Authorization": "Bearer officer-tok"},
            json={
                "complaint_id": c1_id,
                "relationship_type": "duplicate",
                "linking_reason": "Trying duplicate link.",
            },
        )
        assert dup_link_http.status_code == 409

        link_c2 = client.post(
            f"/api/v1/incidents/{inc_id}/complaints",
            headers={"Authorization": "Bearer officer-tok"},
            json={
                "complaint_id": c2_id,
                "relationship_type": "duplicate",
                "similarity_score": by_cid[c2_id]["candidate_score"],
                "linking_reason": "Officer confirmed duplicate water cooler report.",
            },
        )
        assert link_c2.status_code == 201

        # Verify masked user refs & both complaints preserved individually
        inc_list = client.get(
            f"/api/v1/incidents/{inc_id}/complaints",
            headers={"Authorization": "Bearer officer-tok"},
        )
        assert inc_list.status_code == 200
        items = inc_list.json()["items"]
        assert len(items) == 2
        assert all(it["masked_user_ref"].startswith("****") for it in items)
        assert "stu-6001" not in inc_list.text
        assert "stu-6002" not in inc_list.text

        # Student c2 owner can still view their own complaint intact!
        c2_own = client.get(
            f"/api/v1/complaints/{c2_id}?originating_channel=web",
            headers={"Authorization": "Bearer student2-tok"},
        )
        assert c2_own.status_code == 200
        assert c2_own.json()["complaint_id"] == c2_id

        # Unlink c2_id preserves complaint in complaints table & decrements count
        unlink_res = client.delete(
            f"/api/v1/incidents/{inc_id}/complaints/{c2_id}",
            headers={"Authorization": "Bearer officer-tok"},
        )
        assert unlink_res.status_code == 204
        assert (
            client.get(
                f"/api/v1/incidents/{inc_id}",
                headers={"Authorization": "Bearer officer-tok"},
            ).json()["complaint_count"]
            == 1
        )
        assert (
            client.get(
                f"/api/v1/complaints/{c2_id}?originating_channel=web",
                headers={"Authorization": "Bearer student2-tok"},
            ).status_code
            == 200
        )

    # Concurrent advisory-locked linking via async IncidentService directly against PostgreSQL
    container2 = build_default_container(pg_phase6_settings)
    try:
        from uuid import UUID

        inc_uuid = UUID(inc_id)
        race_results = await asyncio.gather(
            container2.incident_service.link_complaint(
                incident_id=inc_uuid,
                payload=IncidentLinkComplaintRequest(
                    complaint_id=c2_id,
                    relationship_type=IncidentRelationshipType.DUPLICATE,
                    linking_reason="Concurrent worker A link.",
                ),
                actor_id="off-race-1",
            ),
            container2.incident_service.link_complaint(
                incident_id=inc_uuid,
                payload=IncidentLinkComplaintRequest(
                    complaint_id=c2_id,
                    relationship_type=IncidentRelationshipType.DUPLICATE,
                    linking_reason="Concurrent worker B link.",
                ),
                actor_id="off-race-2",
            ),
            return_exceptions=True,
        )
        successes = [r for r in race_results if not isinstance(r, BaseException)]
        conflicts = [r for r in race_results if isinstance(r, ConflictError)]
        assert len(successes) == 1
        assert len(conflicts) == 1
        final_inc = await container2.incident_service.get_incident(inc_uuid)
        assert final_inc.complaint_count == 2

        # Verify clean PostgreSQL audits distinguishing AI_SYSTEM from USER actions & no raw text
        dsn, args = build_asyncpg_engine_config(pg_phase6_uri)
        engine = create_async_engine(dsn, connect_args=args)
        try:
            async with engine.connect() as conn:
                ai_actions = (
                    (
                        await conn.execute(
                            text("SELECT action FROM audit_logs WHERE actor_type = 'ai_system'")
                        )
                    )
                    .scalars()
                    .all()
                )
                user_actions = (
                    (
                        await conn.execute(
                            text("SELECT action FROM audit_logs WHERE actor_type = 'user'")
                        )
                    )
                    .scalars()
                    .all()
                )
                assert "duplicate_candidates_evaluated" in ai_actions
                assert "incident_created" in user_actions
                assert "incident_complaint_linked" in user_actions
                assert "incident_complaint_unlinked" in user_actions
                raw_audits = str(
                    (await conn.execute(text("SELECT metadata FROM audit_logs"))).fetchall()
                )
                assert "stu-6001" not in raw_audits
                assert "Water seeping onto exposed electrical" not in raw_audits
        finally:
            await engine.dispose()
    finally:
        await container2.aclose()
