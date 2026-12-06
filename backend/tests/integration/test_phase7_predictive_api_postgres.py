"""PostgreSQL integration tests for Phase 7 prediction, analytics, RBAC, and escalation."""

from __future__ import annotations

import asyncio
import csv
from collections.abc import AsyncIterator, Iterator
from datetime import UTC, datetime, timedelta
from pathlib import Path
from uuid import uuid4

import pytest
from alembic.config import Config
from fastapi.testclient import TestClient
from pgserver.postgres_server import get_server
from sqlalchemy import text
from sqlalchemy.ext.asyncio import create_async_engine

from alembic import command
from app.api.container import build_default_container
from app.core.config import Settings
from app.core.security import ActorContext
from app.database.url import build_asyncpg_engine_config
from app.embeddings.models import compute_content_hash
from app.main import create_app
from app.models.complaint import ComplaintRecord
from app.models.enums import (
    Channel,
    ComplaintStatus,
    Language,
    Role,
    UrgencyLevel,
)
from app.models.historical import HistoricalCaseRecord, ResolutionStatus
from tests.conftest import StubAuthVerifier

pytestmark = pytest.mark.integration

REPO_ROOT = Path(__file__).resolve().parents[3]
BACKEND_DIR = REPO_ROOT / "backend"
HIST_CSV = REPO_ROOT / "datasets" / "mock_grievance_history.csv"
SUPP_CSV = REPO_ROOT / "datasets" / "mock_sla_training_supplement.csv"


def _make_alembic_config(dsn: str) -> Config:
    cfg = Config(str(BACKEND_DIR / "alembic.ini"))
    cfg.set_main_option("script_location", str(BACKEND_DIR / "alembic"))
    cfg.set_main_option("sqlalchemy.url", dsn)
    return cfg


@pytest.fixture
def pg_phase7_uri(tmp_path: Path) -> Iterator[str]:
    """Isolated local PostgreSQL + pgvector instance migrated through 0005."""
    server = get_server(str(tmp_path / "pg_phase7_data"))
    try:
        uri = server.get_uri()
        asyncio.run(asyncio.to_thread(command.upgrade, _make_alembic_config(uri), "head"))
        yield uri
    finally:
        server.cleanup()


@pytest.fixture
async def pg_phase7_settings(pg_phase7_uri: str) -> AsyncIterator[Settings]:
    """Settings wired to local PostgreSQL; resets mutable Phase 7 tables between tests."""
    settings = Settings.for_testing(
        database_url=pg_phase7_uri,
        persistence_backend="postgres",
        database_pool_size=5,
        database_max_overflow=5,
        embedding_provider="mock",
        prediction_enabled=True,
        prediction_min_historical_samples=5,
        prediction_min_department_samples=5,
        prediction_department_backlog_alert_count=5,
        prediction_incident_spike_threshold=3,
        observability_enabled=True,
    )
    yield settings


def _make_auth() -> StubAuthVerifier:
    return StubAuthVerifier(
        {
            "student-tok": ActorContext(actor_id="stu-701", role=Role.STUDENT),
            "officer-tok": ActorContext(actor_id="off-701", role=Role.OFFICER),
            "supervisor-tok": ActorContext(actor_id="sup-701", role=Role.SUPERVISOR),
            "admin-tok": ActorContext(actor_id="adm-701", role=Role.ADMIN),
        }
    )


def _load_training_cases(limit: int = 350) -> list[HistoricalCaseRecord]:
    now = datetime(2026, 10, 1, 0, 0, tzinfo=UTC)
    cases: list[HistoricalCaseRecord] = []
    for path in (HIST_CSV, SUPP_CSV):
        if not path.exists():
            continue
        with path.open("r", encoding="utf-8", newline="") as handle:
            for row in csv.DictReader(handle):
                rep = datetime.fromisoformat(row["reported_at"].replace("Z", "+00:00"))
                res_raw = (row.get("resolved_at") or "").strip()
                res = datetime.fromisoformat(res_raw.replace("Z", "+00:00")) if res_raw else None
                desc = row["description"].strip()
                cat = row["category_code"].strip().lower()
                cases.append(
                    HistoricalCaseRecord(
                        id=uuid4(),
                        historical_case_id=row["historical_case_id"].strip(),
                        category_code=cat,
                        subcategory_code=(row.get("subcategory_code") or "").strip() or None,
                        description=desc,
                        summary=row["summary"].strip(),
                        locality=(row.get("locality") or "").strip() or None,
                        landmark=(row.get("landmark") or "").strip() or None,
                        jurisdiction=row["jurisdiction"].strip(),
                        taluka=(row.get("taluka") or "").strip() or None,
                        reported_at=rep,
                        resolved_at=res,
                        resolution_status=ResolutionStatus(
                            row["resolution_status"].strip().lower()
                        ),
                        resolution_summary=(row.get("resolution_summary") or "").strip() or None,
                        department_code=(row.get("department_code") or "").strip() or None,
                        is_sensitive=(cat == "synthetic_campus_safety"),
                        source_type=row["source_type"].strip(),
                        is_synthetic=True,
                        source_version="p7-pg-v1",
                        raw_record={},
                        content_hash=compute_content_hash(desc),
                        created_at=now,
                        updated_at=now,
                    )
                )
    cases.sort(key=lambda c: (c.reported_at, c.historical_case_id))
    return cases[:limit]


async def test_phase7_postgres_end_to_end_analytics_rbac_and_escalation(
    pg_phase7_settings: Settings,
    pg_phase7_uri: str,
) -> None:
    """Verify full Phase 7 pipeline, RBAC protections, DB persistence, and safety invariants."""
    container = build_default_container(pg_phase7_settings)
    object.__setattr__(container, "auth_verifier", _make_auth())
    app = create_app(settings=pg_phase7_settings, container=container)

    now = datetime.now(UTC)
    cases = _load_training_cases(limit=400)
    await container.historical_repository.apply_historical_cases(
        cases, strategy="overwrite", now=now
    )
    registered_run = await container.sla_prediction_service.train_and_register_from_cases(
        cases,
        model_version="sla-pg-test-1.0",
        training_dataset_version="p7-pg-v1",
        trained_by="adm-701",
    )
    assert registered_run.is_active is True
    assert registered_run.is_experimental is True

    # Seed legacy categories FK & sample active/overdue complaints before handing off to TestClient
    dsn, args = build_asyncpg_engine_config(pg_phase7_uri)
    engine = create_async_engine(dsn, connect_args=args)
    try:
        async with engine.begin() as conn:
            for code in (
                "synthetic_water_supply",
                "synthetic_campus_safety",
                "synthetic_sparse_cat",
            ):
                await conn.execute(
                    text(
                        "INSERT INTO categories (code, label_en, label_hi, label_mr, "
                        "is_active, sort_order) VALUES "
                        "(:code, :label, :label, :label, true, 10) ON CONFLICT DO NOTHING"
                    ),
                    {"code": code, "label": code.replace("_", " ").title()},
                )
    finally:
        await engine.dispose()

    c_water = ComplaintRecord(
        complaint_id="HF-2026-23456789",
        originating_channel=Channel.TELEGRAM,
        channel_user_ref="tg:stu-pg-1",
        channel_identity_verified=False,
        language=Language.EN,
        category_code="synthetic_water_supply",
        category_label="Synthetic Water Supply",
        description="Main drinking water cooler pipe leaking at Hostel Block B washroom bay.",
        location="Hostel Block B",
        urgency=UrgencyLevel.HIGH,
        status=ComplaintStatus.AWAITING_REVIEW,
        confirmed_by_submitter=True,
        created_at=now - timedelta(days=7),  # Overdue relative to 5d SLA
        updated_at=now - timedelta(days=7),
    )
    c_sparse = ComplaintRecord(
        complaint_id="HF-2026-3456789A",
        originating_channel=Channel.WEB,
        channel_user_ref="stu-pg-2",
        channel_identity_verified=False,
        language=Language.EN,
        category_code="synthetic_sparse_cat",
        category_label="Synthetic Sparse Cat",
        description="New green audit tracking request with zero historical records.",
        location="South Block",
        urgency=UrgencyLevel.NORMAL,
        status=ComplaintStatus.AWAITING_REVIEW,
        confirmed_by_submitter=True,
        created_at=now - timedelta(hours=2),
        updated_at=now - timedelta(hours=2),
    )
    await container.complaint_repository.create(c_water)
    await container.complaint_repository.create(c_sparse)
    # Dispose pre-seeding pool so TestClient's event loop creates clean asyncpg connections.
    await container.aclose()

    with TestClient(app) as client:
        # Import master data categories matching complaint submission
        dept_csv = (
            "department_code,department_name,jurisdiction,taluka,is_active\n"
            "SYNTH_DEPT_WATER,Water Engineering,Synthetic Campus Zone,Taluka Alpha,true\n"
            "SYNTH_DEPT_SAFETY,Campus Safety,Synthetic Campus Zone,Taluka Alpha,true\n"
            "DEPT_SPARSE_ZERO,Zero History Unit,Synthetic Campus Zone,Taluka Alpha,true\n"
        )
        cat_csv = (
            "category_code,category_name,subcategory_code,subcategory_name,description,"
            "is_sensitive,requires_identity_hiding,requires_human_review,auto_resolution_allowed,"
            "default_sla_days,department_code,is_active\n"
            "synthetic_water_supply,Water Supply,,,Pipelines and coolers,false,false,false,"
            "false,5,SYNTH_DEPT_WATER,true\n"
            "synthetic_campus_safety,Campus Safety,,,Safety reports,true,true,true,false,3,"
            "SYNTH_DEPT_SAFETY,true\n"
            "synthetic_sparse_cat,Sparse Category,,,Zero history dept category,false,false,false,"
            "false,7,DEPT_SPARSE_ZERO,true\n"
        )
        imp = client.post(
            "/api/v1/admin/master-data/import",
            headers={"Authorization": "Bearer admin-tok"},
            json={
                "departments_csv": dept_csv,
                "categories_csv": cat_csv,
                "source_version": "p7-pg-md",
            },
        )
        assert imp.status_code == 200, imp.text

        # Create an incident containing c_water
        inc_resp = client.post(
            "/api/v1/incidents",
            headers={"Authorization": "Bearer officer-tok"},
            json={
                "title": "PG Hostel Block B Water Pipe Incident",
                "category_code": "synthetic_water_supply",
                "jurisdiction": "Synthetic Campus Zone",
                "locality": "Hostel Block B",
                "initial_complaint_id": c_water.complaint_id,
                "linking_reason": "Phase 7 risk test cluster",
            },
        )
        assert inc_resp.status_code == 201, inc_resp.text
        inc_id = inc_resp.json()["incident_id"]

        # 1. Fail-closed RBAC: unauthenticated = 401; student = 403 on all Phase 7 endpoints
        for method, path in (
            ("GET", "/api/v1/analytics/sla"),
            ("GET", "/api/v1/analytics/departments"),
            ("GET", "/api/v1/analytics/trends"),
            ("GET", "/api/v1/analytics/drift"),
            ("GET", f"/api/v1/complaints/{c_water.complaint_id}/prediction"),
            ("GET", f"/api/v1/incidents/{inc_id}/risk"),
            ("GET", "/api/v1/recommendations"),
            ("POST", "/api/v1/recommendations/refresh"),
        ):
            assert client.request(method, path).status_code == 401
            assert (
                client.request(
                    method, path, headers={"Authorization": "Bearer student-tok"}
                ).status_code
                == 403
            )

        # Officer denied supervisor-only /analytics/drift
        assert (
            client.get(
                "/api/v1/analytics/drift",
                headers={"Authorization": "Bearer officer-tok"},
            ).status_code
            == 403
        )
        assert (
            client.get(
                "/api/v1/analytics/drift",
                headers={"Authorization": "Bearer supervisor-tok"},
            ).status_code
            == 200
        )

        # 2. Officer queries predictions & analytics
        pred_resp = client.get(
            f"/api/v1/complaints/{c_water.complaint_id}/prediction",
            headers={"Authorization": "Bearer officer-tok"},
        )
        assert pred_resp.status_code == 200, pred_resp.text
        p_json = pred_resp.json()
        assert p_json["prediction_status"] == "completed"
        assert p_json["is_experimental"] is True
        assert p_json["is_already_overdue"] is True
        assert p_json["risk_level"] in {"high", "critical"}

        # Sparse department returns insufficient_data cleanly
        sparse_resp = client.get(
            f"/api/v1/complaints/{c_sparse.complaint_id}/prediction",
            params={"department_code": "DEPT_SPARSE_ZERO"},
            headers={"Authorization": "Bearer officer-tok"},
        )
        assert sparse_resp.status_code == 200, sparse_resp.text
        assert sparse_resp.json()["prediction_status"] == "insufficient_data"
        assert sparse_resp.json()["predicted_resolution_days"] is None

        assert (
            client.get(
                "/api/v1/analytics/sla", headers={"Authorization": "Bearer officer-tok"}
            ).status_code
            == 200
        )
        dept_res = client.get(
            "/api/v1/analytics/departments",
            headers={"Authorization": "Bearer officer-tok"},
        )
        assert dept_res.status_code == 200
        assert (
            client.get(
                "/api/v1/analytics/trends", headers={"Authorization": "Bearer officer-tok"}
            ).status_code
            == 200
        )
        risk_res = client.get(
            f"/api/v1/incidents/{inc_id}/risk",
            headers={"Authorization": "Bearer officer-tok"},
        )
        assert risk_res.status_code == 200
        assert risk_res.json()["overdue_linked_complaints"] == 1

        # 3. Proactive recommendations refresh + human authorization review persisted in PostgreSQL
        rec_ref = client.post(
            "/api/v1/recommendations/refresh",
            headers={"Authorization": "Bearer officer-tok"},
        )
        assert rec_ref.status_code == 200, rec_ref.text
        rec_items = rec_ref.json()["items"]
        assert len(rec_items) >= 1
        sup_item = next(
            i for i in rec_items if i["recommendation_type"] == "supervisor_notification"
        )
        # Officer cannot approve supervisor notification
        assert (
            client.post(
                f"/api/v1/recommendations/{sup_item['recommendation_id']}/review",
                headers={"Authorization": "Bearer officer-tok"},
                json={"decision": "approved", "review_notes": "Attempt unauthorized approve"},
            ).status_code
            == 403
        )
        # Supervisor approves escalation
        sup_review = client.post(
            f"/api/v1/recommendations/{sup_item['recommendation_id']}/review",
            headers={"Authorization": "Bearer supervisor-tok"},
            json={"decision": "approved", "review_notes": "Approved urgent maintenance triage."},
        )
        assert sup_review.status_code == 200, sup_review.text
        assert sup_review.json()["status"] == "approved"
        assert sup_review.json()["reviewed_by_actor_id"] is not None

    # Verify PostgreSQL persistence tables cleanly after TestClient closes
    engine2 = create_async_engine(dsn, connect_args=args)
    try:
        async with engine2.connect() as conn:
            pred_cnt = (
                await conn.execute(text("SELECT COUNT(*) FROM complaint_sla_predictions"))
            ).scalar_one()
            rec_cnt = (
                await conn.execute(text("SELECT COUNT(*) FROM proactive_recommendations"))
            ).scalar_one()
            run_cnt = (
                await conn.execute(text("SELECT COUNT(*) FROM predictive_model_runs"))
            ).scalar_one()
            assert pred_cnt >= 2
            assert rec_cnt >= 1
            assert run_cnt == 1
    finally:
        await engine2.dispose()
