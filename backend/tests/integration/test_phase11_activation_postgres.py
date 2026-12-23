"""Local PostgreSQL + pgvector E2E verification for migration 0010 & activation features."""

from __future__ import annotations

import json
import threading
from collections.abc import Iterator
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

import pytest
from alembic.config import Config
from pgserver.postgres_server import get_server
from pydantic import SecretStr
from sqlalchemy import text
from sqlalchemy.ext.asyncio import create_async_engine

from alembic import command
from app.api.container import build_default_container
from app.core.config import Settings
from app.models.enums import (
    Channel,
    ComplaintStatus,
    Environment,
    Language,
    SentimentLabel,
    UrgencyLevel,
    WebhookDispatchStatus,
)
from app.schemas.complaint import ComplaintCreateRequest
from app.schemas.master_data import MasterDataImportRequest

pytestmark = pytest.mark.integration

REPO_ROOT = Path(__file__).resolve().parents[3]
BACKEND_DIR = REPO_ROOT / "backend"


@pytest.fixture(scope="module")
def local_pg_dsn(tmp_path_factory: pytest.TempPathFactory) -> Iterator[str]:
    server = get_server(str(tmp_path_factory.mktemp("pg_phase11_data")))
    sync_dsn = str(server.get_uri())
    async_dsn = sync_dsn.replace("postgresql://", "postgresql+asyncpg://", 1)
    cfg = Config(str(BACKEND_DIR / "alembic.ini"))
    cfg.set_main_option("script_location", str(BACKEND_DIR / "alembic"))
    cfg.set_main_option("sqlalchemy.url", sync_dsn)
    command.upgrade(cfg, "head")
    yield async_dsn
    server.cleanup()


@pytest.mark.asyncio
async def test_postgres_migration_0010_webhooks_sentiment_and_auto_resolution(
    local_pg_dsn: str,
) -> None:
    engine = create_async_engine(local_pg_dsn)
    async with engine.connect() as conn:
        rev = (await conn.execute(text("SELECT version_num FROM alembic_version"))).scalar_one()
        assert rev in {"0010_phase4_activation_features", "0011_assignment_engine"}
        cols = {
            row[0]
            for row in (
                await conn.execute(
                    text(
                        "SELECT column_name FROM information_schema.columns "
                        "WHERE table_name = 'complaints'"
                    )
                )
            ).fetchall()
        }
        assert {
            "sentiment_label",
            "sentiment_confidence",
            "sentiment_provider",
            "sentiment_analyzed_at",
        }.issubset(cols)
        wh_exists = (
            await conn.execute(text("SELECT to_regclass('public.department_webhook_deliveries')"))
        ).scalar_one()
        assert wh_exists == "department_webhook_deliveries"
    await engine.dispose()

    received_payloads: list[dict[str, Any]] = []

    class _Handler(BaseHTTPRequestHandler):
        def do_POST(self) -> None:
            length = int(self.headers.get("Content-Length", "0"))
            raw = self.rfile.read(length)
            received_payloads.append(json.loads(raw.decode("utf-8")))
            self.send_response(200)
            self.end_headers()
            self.wfile.write(b'{"ok":true}')

        def log_message(self, format: str, *args: Any) -> None:
            return

    httpd = ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
    port = httpd.server_address[1]
    thread = threading.Thread(target=httpd.serve_forever, daemon=True)
    thread.start()

    settings = Settings(
        environment=Environment.TEST,
        persistence_backend="postgres",
        database_url=SecretStr(local_pg_dsn),
        database_ssl_mode="disable",
        auth_jwt_secret=SecretStr("pg-integration-test-secret-key-32-chars!"),
        department_webhook_enabled=True,
        department_webhook_allow_test_local=True,
        department_webhook_max_retries=2,
    )
    container = build_default_container(settings)
    assert container.database_manager is not None
    container.database_manager.initialize()
    try:
        depts_csv = (REPO_ROOT / "datasets" / "department_directory.csv").read_text(
            encoding="utf-8"
        )
        cats_csv = (REPO_ROOT / "datasets" / "grievance_category_master.csv").read_text(
            encoding="utf-8"
        )
        maps_csv = (REPO_ROOT / "datasets" / "category_department_mappings.csv").read_text(
            encoding="utf-8"
        )
        await container.master_data_service.validate_or_import(
            MasterDataImportRequest(
                departments_csv=depts_csv,
                categories_csv=cats_csv,
                mappings_csv=maps_csv,
                source_version="synthetic-pg-v1",
                dry_run=False,
            ),
            actor_id="admin_pg",
        )
        dept = await container.master_data_repository.get_department("synth_facilities_maint")
        assert dept is not None
        now = container.clock.now_utc()
        await container.master_data_repository.apply_import_batch(
            departments=[
                dept.model_copy(
                    update={"mock_webhook_endpoint": f"http://127.0.0.1:{port}/hook"}
                )
            ],
            categories=[],
            mappings=[],
            update_strategy="overwrite",
            now=now,
        )

        created = await container.complaint_service.create_complaint(
            ComplaintCreateRequest(
                originating_channel=Channel.WEB,
                channel_user_ref="pg_citizen_1",
                language=Language.EN,
                category_code="routine_lighting",
                description="Classroom tube light broken in Room 204 since morning.",
                location="Academic Block Room 204",
                urgency=UrgencyLevel.NORMAL,
                confirmed_by_submitter=True,
                classification_confidence=0.95,
            )
        )
        assert created.status == ComplaintStatus.RESOLUTION_PROPOSED
        assert created.sentiment_label == SentimentLabel.NEGATIVE

        deliveries = await container.department_webhook_delivery_repository.list_for_complaint(
            created.complaint_id
        )
        assert len(deliveries) == 1
        assert deliveries[0].delivery_status == WebhookDispatchStatus.DELIVERED
        assert len(received_payloads) == 1
        assert received_payloads[0]["complaint_id"] == created.complaint_id
    finally:
        httpd.shutdown()
        httpd.server_close()
        await container.aclose()
