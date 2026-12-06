"""Unit tests for Phase 6 dataset generation, historical CSV import, and embeddings."""

from __future__ import annotations

import csv
import importlib.util
import sys
from pathlib import Path

import pytest
from pydantic import ValidationError

from app.core.config import Settings
from app.core.errors import ConflictError, ValidationAppError
from app.embeddings.models import compute_content_hash
from app.embeddings.providers.base import (
    EmbeddingDimensionMismatchError,
    EmbeddingInvalidOutputError,
    EmbeddingProviderTimeoutError,
    EmbeddingProviderUnavailableError,
)
from app.embeddings.providers.factory import build_embedding_provider
from app.embeddings.providers.mock import MockEmbeddingProvider
from app.embeddings.services.embedding_service import EmbeddingService
from app.historical.services.import_service import HistoricalImportService
from app.infrastructure.audit import InMemoryAuditSink
from app.infrastructure.complaint_repository import InMemoryCategoryRepository
from app.infrastructure.historical_repository import InMemoryHistoricalRepository
from app.infrastructure.observability import StructuredLocalTracer
from app.models.enums import ActorType
from app.schemas.historical import EmbeddingRebuildRequest, HistoricalImportRequest
from tests.conftest import FixedClock

pytestmark = pytest.mark.unit

REPO_ROOT = Path(__file__).resolve().parents[3]
GENERATOR_PATH = REPO_ROOT / "scripts" / "generate_mock_grievance_history.py"
DATASET_PATH = REPO_ROOT / "datasets" / "mock_grievance_history.csv"


def _make_import_harness(
    *,
    settings: Settings | None = None,
    provider: MockEmbeddingProvider | None = None,
    schema_dimensions: int | None = None,
) -> tuple[
    HistoricalImportService,
    InMemoryHistoricalRepository,
    InMemoryAuditSink,
    MockEmbeddingProvider,
]:
    cfg = settings or Settings.for_testing(embedding_provider="mock", embedding_dimensions=384)
    clock = FixedClock()
    audit_sink = InMemoryAuditSink()
    tracer = StructuredLocalTracer(enabled=True)
    emb_provider = provider or MockEmbeddingProvider(dimensions=cfg.embedding_dimensions)
    hist_repo = InMemoryHistoricalRepository(
        schema_dimensions=schema_dimensions or cfg.embedding_dimensions
    )
    emb_svc = EmbeddingService(
        provider=emb_provider,
        audit_sink=audit_sink,
        clock=clock,
        settings=cfg,
        tracer=tracer,
        schema_dimensions=schema_dimensions or cfg.embedding_dimensions,
    )
    import_svc = HistoricalImportService(
        historical_repo=hist_repo,
        embedding_service=emb_svc,
        audit_sink=audit_sink,
        clock=clock,
        settings=cfg,
        legacy_category_repo=InMemoryCategoryRepository(),
        schema_dimensions=schema_dimensions or cfg.embedding_dimensions,
    )
    return import_svc, hist_repo, audit_sink, emb_provider


def test_generated_synthetic_dataset_is_reproducible_pii_free_and_800_rows() -> None:
    """Verify mock_grievance_history.csv matches seeded script cleanly and omits PII."""
    assert DATASET_PATH.exists()
    spec = importlib.util.spec_from_file_location("gen_hist", GENERATOR_PATH)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    sys.modules["gen_hist"] = mod
    try:
        spec.loader.exec_module(mod)
    finally:
        sys.modules.pop("gen_hist", None)

    expected_a = mod.build_synthetic_records(count=800, seed=mod.RANDOM_SEED)
    expected_b = mod.build_synthetic_records(count=800, seed=mod.RANDOM_SEED)
    assert expected_a == expected_b
    assert len(expected_a) == 800

    with DATASET_PATH.open("r", encoding="utf-8", newline="") as handle:
        disk_rows = list(csv.DictReader(handle))
    assert len(disk_rows) == 800
    assert disk_rows == expected_a
    assert all(r["is_synthetic"] == "true" for r in disk_rows)
    assert all(r["source_type"] == "synthetic_seed_v1" for r in disk_rows)
    raw_blob = DATASET_PATH.read_text(encoding="utf-8")
    assert "@gmail.com" not in raw_blob and "+91" not in raw_blob


@pytest.mark.asyncio
async def test_historical_csv_validation_rollback_idempotency_and_strategy() -> None:
    """Test valid 800-row import, malformed rejections (0 commits/0 embeddings), and strategy."""
    import_svc, hist_repo, audit_sink, provider = _make_import_harness()
    csv_text = DATASET_PATH.read_text(encoding="utf-8")

    # 1. Dry run previews without persisting records or embeddings
    dry = await import_svc.validate_or_import(
        HistoricalImportRequest(
            csv_content=csv_text,
            source_version="hist-v1",
            filename="mock_grievance_history.csv",
        ),
        actor_id="adm-1",
        dry_run=True,
    )
    assert dry.valid is True
    assert dry.dry_run is True
    assert dry.inserted_rows == 800
    assert await hist_repo.count_historical_cases() == 0
    assert provider.call_count == 0

    # 2. Invalid CSV cases must reject completely with 0 rows & 0 embeddings
    bad_payloads = [
        ("missing_header", "historical_case_id,summary\nHIST-1,Missing required fields\n"),
        (
            "bad_timestamp",
            "historical_case_id,category_code,description,summary,jurisdiction,reported_at,"
            "resolved_at,resolution_status,source_type,is_synthetic\n"
            "HIST-9991,synthetic_water_supply,Water leak,Water leak,North,not-a-date,,resolved,"
            "synthetic,true\n",
        ),
        (
            "resolved_before_reported",
            "historical_case_id,category_code,description,summary,jurisdiction,reported_at,"
            "resolved_at,resolution_status,source_type,is_synthetic\n"
            "HIST-9992,synthetic_water_supply,Water leak,Water leak,North,"
            "2026-05-05T10:00:00Z,2026-05-01T10:00:00Z,resolved,synthetic,true\n",
        ),
        (
            "duplicate_ids",
            "historical_case_id,category_code,description,summary,jurisdiction,reported_at,"
            "resolution_status,source_type,is_synthetic\n"
            "HIST-DUP,synthetic_water_supply,Desc A,Sum A,North,"
            "2026-01-01T00:00:00Z,pending,synthetic,true\n"
            "HIST-DUP,synthetic_water_supply,Desc B,Sum B,North,"
            "2026-01-02T00:00:00Z,pending,synthetic,true\n",
        ),
        (
            "bad_synthetic_flag",
            "historical_case_id,category_code,description,summary,jurisdiction,reported_at,"
            "resolution_status,source_type,is_synthetic\n"
            "HIST-9993,synthetic_water_supply,Desc A,Sum A,North,"
            "2026-01-01T00:00:00Z,pending,synthetic,maybe\n",
        ),
    ]
    for label, bad_csv in bad_payloads:
        res = await import_svc.validate_or_import(
            HistoricalImportRequest(csv_content=bad_csv, source_version=f"bad-{label}"),
            actor_id="adm-1",
            dry_run=False,
        )
        assert res.valid is False, label
        assert len(res.errors) >= 1, label
        assert res.embeddings_generated == 0
        assert await hist_repo.count_historical_cases() == 0

    # Category strict check rejects unknown categories
    bad_cat = await import_svc.validate_or_import(
        HistoricalImportRequest(
            csv_content=(
                "historical_case_id,category_code,description,summary,jurisdiction,reported_at,"
                "resolution_status,source_type,is_synthetic\n"
                "HIST-9994,nonexistent_cat,Desc A,Sum A,North,2026-01-01T00:00:00Z,pending,"
                "synthetic,true\n"
            ),
            source_version="bad-cat",
            validate_categories=True,
        ),
        actor_id="adm-1",
    )
    assert bad_cat.valid is False

    # 3. Full transactional 800-row import succeeds and generates batch embeddings
    imported = await import_svc.validate_or_import(
        HistoricalImportRequest(
            csv_content=csv_text,
            source_version="hist-v1",
            filename="mock_grievance_history.csv",
        ),
        actor_id="adm-1",
    )
    assert imported.valid is True
    assert imported.inserted_rows == 800
    assert imported.embeddings_generated == 800
    assert await hist_repo.count_historical_cases() == 800
    calls_after_first = provider.call_count
    assert calls_after_first == 25  # ceil(800 / 32) chunks

    # 4. Idempotent replay with same checksum + strategy performs 0 duplicate writes
    replay = await import_svc.validate_or_import(
        HistoricalImportRequest(csv_content=csv_text, source_version="hist-v1"),
        actor_id="adm-1",
    )
    assert replay.idempotent_replay is True
    assert replay.inserted_rows == 0
    assert provider.call_count == calls_after_first

    # Same version with different content fails with ConflictError
    with pytest.raises(ConflictError):
        await import_svc.validate_or_import(
            HistoricalImportRequest(
                csv_content=(
                    "historical_case_id,category_code,description,summary,jurisdiction,reported_at,"
                    "resolution_status,source_type,is_synthetic\n"
                    "HIST-0001,synthetic_water_supply,Modified,Modified,North,"
                    "2026-01-01T00:00:00Z,resolved,synthetic,true\n"
                ),
                source_version="hist-v1",
            ),
            actor_id="adm-1",
        )

    # 5. preserve_existing skips overwriting existing record, overwrite replaces explicitly
    small_update = (
        "historical_case_id,category_code,description,summary,jurisdiction,reported_at,"
        "resolution_status,source_type,is_synthetic\n"
        "HIST-0001,synthetic_water_supply,Updated synthetic wording,Updated sum,"
        "Synthetic Campus Zone,2026-01-01T00:00:00Z,resolved,synthetic_v2,true\n"
    )
    preserved = await import_svc.validate_or_import(
        HistoricalImportRequest(
            csv_content=small_update,
            source_version="hist-preserve",
            update_strategy="preserve_existing",
        ),
        actor_id="adm-1",
    )
    assert preserved.skipped_rows == 1
    case_before = await hist_repo.get_historical_case("HIST-0001")
    assert case_before is not None
    assert "Updated synthetic wording" not in case_before.description

    overwritten = await import_svc.validate_or_import(
        HistoricalImportRequest(
            csv_content=small_update,
            source_version="hist-overwrite",
            update_strategy="overwrite",
        ),
        actor_id="adm-1",
    )
    assert overwritten.updated_rows == 1
    case_after = await hist_repo.get_historical_case("HIST-0001")
    assert case_after is not None
    assert case_after.description == "Updated synthetic wording"
    assert len(await audit_sink.list_entries()) >= 3


@pytest.mark.asyncio
async def test_embedding_service_errors_reuse_hash_change_and_model_rebuild() -> None:
    """Validate dimension parity, error normalization, incremental reuse, and rebuild."""
    # Incompatible duplicate threshold/weights settings raise ValidationError
    with pytest.raises(ValidationError):
        Settings.for_testing(duplicate_related_threshold=0.90, duplicate_likely_threshold=0.80)
    with pytest.raises(ValidationError):
        Settings.for_testing(
            duplicate_weight_semantic=0.0,
            duplicate_weight_geographic=0.0,
            duplicate_weight_temporal=0.0,
            duplicate_weight_category=0.0,
        )

    # Incompatible schema vs provider dimensions
    cfg = Settings.for_testing(embedding_dimensions=384)
    wrong_svc, _, _, _ = _make_import_harness(
        settings=cfg,
        provider=MockEmbeddingProvider(dimensions=128),
        schema_dimensions=384,
    )
    with pytest.raises(EmbeddingDimensionMismatchError):
        await wrong_svc._embedding_service.generate_single("Water cooler leak")

    # Wrong vector length returned dynamically by faulty provider
    bad_dim_svc, _, _, _ = _make_import_harness(
        settings=cfg,
        provider=MockEmbeddingProvider(
            dimensions=384, failure_mode="wrong_dimensions", fail_attempts=1
        ),
    )
    with pytest.raises(EmbeddingDimensionMismatchError):
        await bad_dim_svc._embedding_service.generate_single("Water cooler leak")

    # Empty input, provider outage, timeout, disabled mode, nan output
    norm_svc, hist_repo, _, mock_prov = _make_import_harness(settings=cfg)
    with pytest.raises(ValidationAppError):
        await norm_svc._embedding_service.generate_single("   ")

    unavail_svc, _, _, _ = _make_import_harness(
        settings=cfg,
        provider=MockEmbeddingProvider(failure_mode="unavailable", fail_attempts=2),
    )
    with pytest.raises(EmbeddingProviderUnavailableError):
        await unavail_svc._embedding_service.generate_single("Water leak")

    timeout_svc, _, _, _ = _make_import_harness(
        settings=cfg,
        provider=MockEmbeddingProvider(failure_mode="timeout", fail_attempts=2),
    )
    with pytest.raises(EmbeddingProviderTimeoutError):
        await timeout_svc._embedding_service.generate_single("Water leak")

    nan_svc, _, _, _ = _make_import_harness(
        settings=cfg,
        provider=MockEmbeddingProvider(failure_mode="nan_vector", fail_attempts=2),
    )
    with pytest.raises(EmbeddingInvalidOutputError):
        await nan_svc._embedding_service.generate_single("Water leak")

    disabled_provider = build_embedding_provider(
        Settings.for_testing(embedding_provider="disabled")
    )
    with pytest.raises(EmbeddingProviderUnavailableError):
        await disabled_provider.generate_embedding("Water leak")

    # Incremental reuse vs content_hash change vs model change
    sample_csv = (
        "historical_case_id,category_code,description,summary,jurisdiction,reported_at,"
        "resolution_status,source_type,is_synthetic\n"
        "HIST-A1,synthetic_water_supply,Water pipe leaking,Water leak,North,"
        "2026-01-01T00:00:00Z,resolved,synthetic,true\n"
        "HIST-A2,synthetic_sanitation,Garbage near square,Garbage,North,"
        "2026-01-02T00:00:00Z,pending,synthetic,true\n"
    )
    await norm_svc.validate_or_import(
        HistoricalImportRequest(csv_content=sample_csv, source_version="v-inc-1"),
        actor_id="adm-1",
    )
    calls_init = mock_prov.call_count
    rebuilt_reuse = await norm_svc.rebuild_embeddings(
        EmbeddingRebuildRequest(target="historical", force_rebuild=False),
        actor_id="adm-1",
    )
    assert rebuilt_reuse.reused_count == 2
    assert rebuilt_reuse.rebuilt_count == 0
    assert mock_prov.call_count == calls_init  # Existing hashes reused without calling provider

    # Mutate content_hash via overwrite import; rebuild updates only changed hash
    changed_csv = (
        "historical_case_id,category_code,description,summary,jurisdiction,reported_at,"
        "resolution_status,source_type,is_synthetic\n"
        "HIST-A1,synthetic_water_supply,Updated water pipe leak text,Water leak,North,"
        "2026-01-01T00:00:00Z,resolved,synthetic,true\n"
    )
    assert compute_content_hash("Updated water pipe leak text") != compute_content_hash(
        "Water pipe leaking"
    )
    await norm_svc.validate_or_import(
        HistoricalImportRequest(
            csv_content=changed_csv,
            source_version="v-inc-2",
            update_strategy="overwrite",
            generate_embeddings=False,
        ),
        actor_id="adm-1",
    )
    rebuilt_partial = await norm_svc.rebuild_embeddings(
        EmbeddingRebuildRequest(target="historical", force_rebuild=False),
        actor_id="adm-1",
    )
    assert rebuilt_partial.reused_count == 1
    assert rebuilt_partial.rebuilt_count == 1

    # Model version change triggers clean rebuild of all cases under new model
    cfg_v2 = Settings.for_testing(embedding_model="mock-grievance-embedding-v2")
    audit2 = InMemoryAuditSink()
    svc_v2 = HistoricalImportService(
        historical_repo=hist_repo,
        embedding_service=EmbeddingService(
            provider=MockEmbeddingProvider(model_name="mock-grievance-embedding-v2"),
            audit_sink=audit2,
            clock=FixedClock(),
            settings=cfg_v2,
        ),
        audit_sink=audit2,
        clock=FixedClock(),
        settings=cfg_v2,
    )
    status_before = await svc_v2.get_embedding_status()
    assert status_before.model_mismatch_count == 2
    rebuilt_v2 = await svc_v2.rebuild_embeddings(
        EmbeddingRebuildRequest(target="historical", force_rebuild=False),
        actor_id="adm-1",
    )
    assert rebuilt_v2.rebuilt_count == 2
    status_after = await svc_v2.get_embedding_status()
    assert status_after.model_mismatch_count == 0
    assert any(e.actor_type == ActorType.AI_SYSTEM for e in await audit2.list_entries())
