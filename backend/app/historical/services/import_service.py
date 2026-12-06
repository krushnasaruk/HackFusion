"""Transactional historical dataset validation, import, and pgvector indexing service."""

from __future__ import annotations

import logging
from uuid import uuid4

from app.core.config import Settings
from app.core.errors import ConflictError, NotFoundError, ValidationAppError
from app.core.logging import APP_LOGGER_NAME
from app.core.security import mask_identifier
from app.database.engine import NoOpTransactionManager, TransactionManager
from app.embeddings.models import compute_content_hash
from app.embeddings.services.embedding_service import EmbeddingService
from app.historical.csv_importer import parse_historical_csv
from app.interfaces.audit import AuditSink
from app.interfaces.clock import Clock
from app.interfaces.complaint import CategoryRepository
from app.interfaces.historical import HistoricalRepository, VectorEmbeddingUpsert
from app.interfaces.master_data import MasterDataRepository, UpdateStrategy
from app.models.audit import AuditEntry
from app.models.enums import ActorType
from app.models.historical import HistoricalCaseRecord, HistoricalImportRecord, ResolutionStatus
from app.schemas.historical import (
    EmbeddingRebuildRequest,
    EmbeddingRebuildResponse,
    EmbeddingStatusResponse,
    HistoricalCaseListResponse,
    HistoricalCaseResponse,
    HistoricalImportListResponse,
    HistoricalImportRecordResponse,
    HistoricalImportRequest,
    HistoricalImportSummary,
)

_import_logger = logging.getLogger(f"{APP_LOGGER_NAME}.historical.import")


class HistoricalImportService:
    """Service coordinating validated historical imports and embedding maintenance."""

    def __init__(
        self,
        *,
        historical_repo: HistoricalRepository,
        embedding_service: EmbeddingService,
        audit_sink: AuditSink,
        clock: Clock,
        settings: Settings,
        master_repo: MasterDataRepository | None = None,
        legacy_category_repo: CategoryRepository | None = None,
        transaction_manager: TransactionManager | None = None,
        schema_dimensions: int | None = None,
    ) -> None:
        self._repo = historical_repo
        self._embedding_service = embedding_service
        self._audit_sink = audit_sink
        self._clock = clock
        self._settings = settings
        self._master_repo = master_repo
        self._legacy_repo = legacy_category_repo
        self._tx = transaction_manager or NoOpTransactionManager()
        self._schema_dimensions = schema_dimensions or settings.embedding_dimensions

    async def _load_known_categories(self) -> frozenset[str]:
        known: set[str] = set()
        if self._master_repo is not None and await self._master_repo.has_authoritative_categories():
            rows = await self._master_repo.list_grievance_categories(
                active_only=False,
                limit=self._settings.master_data_import_max_rows,
                offset=0,
            )
            known.update(r.category_code for r in rows)
        if self._legacy_repo is not None:
            for item in await self._legacy_repo.list_categories():
                known.add(item.code)
        return frozenset(known)

    async def validate_or_import(
        self,
        payload: HistoricalImportRequest,
        *,
        actor_id: str,
        dry_run: bool = False,
        request_id: str | None = None,
    ) -> HistoricalImportSummary:
        """Validate CSV rows atomically; optionally persist records & generate embeddings."""
        strategy: UpdateStrategy = payload.update_strategy
        now = self._clock.now_utc()
        known_categories: frozenset[str] | None = None
        if payload.validate_categories:
            known_categories = await self._load_known_categories()

        parsed = parse_historical_csv(
            payload.csv_content,
            source_version=payload.source_version.strip(),
            max_file_size=self._settings.historical_import_max_file_size,
            max_rows=self._settings.historical_import_max_rows,
            now=now,
            known_categories=known_categories,
        )

        if not parsed.is_valid:
            # Strictly reject invalid datasets: never commit rows or generate embeddings.
            return HistoricalImportSummary(
                dry_run=dry_run,
                valid=False,
                source_version=payload.source_version.strip(),
                source_type=parsed.dominant_source_type,
                checksum_sha256=parsed.checksum_sha256,
                total_rows=parsed.total_rows,
                inserted_rows=0,
                updated_rows=0,
                skipped_rows=parsed.total_rows,
                embeddings_generated=0,
                idempotent_replay=False,
                errors=list(parsed.errors),
            )

        if dry_run:
            return HistoricalImportSummary(
                dry_run=True,
                valid=True,
                source_version=payload.source_version.strip(),
                source_type=parsed.dominant_source_type,
                checksum_sha256=parsed.checksum_sha256,
                total_rows=parsed.total_rows,
                inserted_rows=len(parsed.cases),
                updated_rows=0,
                skipped_rows=0,
                embeddings_generated=0,
                idempotent_replay=False,
                errors=[],
            )

        existing_batch = await self._repo.get_import_by_source_version(
            payload.source_version.strip()
        )
        if existing_batch is not None:
            if (
                existing_batch.checksum_sha256 == parsed.checksum_sha256
                and existing_batch.update_strategy == strategy
            ):
                return HistoricalImportSummary(
                    dry_run=False,
                    valid=True,
                    source_version=existing_batch.source_version,
                    source_type=existing_batch.source_type,
                    checksum_sha256=existing_batch.checksum_sha256,
                    total_rows=existing_batch.total_rows,
                    inserted_rows=0,
                    updated_rows=0,
                    skipped_rows=existing_batch.total_rows,
                    embeddings_generated=0,
                    idempotent_replay=True,
                    errors=[],
                )
            raise ConflictError(
                f"Historical source_version '{existing_batch.source_version}' already imported "
                "with different content or update strategy.",
                code="historical_import_version_conflict",
            )

        async with self._tx.transaction():
            apply_res = await self._repo.apply_historical_cases(
                parsed.cases,
                strategy=strategy,
                now=now,
            )
            batch_record = HistoricalImportRecord(
                id=uuid4(),
                source_version=payload.source_version.strip(),
                source_type=parsed.dominant_source_type,
                filename=payload.filename,
                checksum_sha256=parsed.checksum_sha256,
                total_rows=parsed.total_rows,
                inserted_rows=apply_res.inserted_rows,
                updated_rows=apply_res.updated_rows,
                skipped_rows=apply_res.skipped_rows,
                update_strategy=strategy,
                imported_by=mask_identifier(actor_id),
                created_at=now,
            )
            await self._repo.record_import_batch(batch_record)
            await self._audit_sink.record(
                AuditEntry(
                    actor_type=ActorType.USER,
                    actor_id=actor_id,
                    action="historical_dataset_imported",
                    timestamp=now,
                    component_id="historical_import_service",
                    reason=(
                        f"Imported synthetic historical batch '{batch_record.source_version}' "
                        f"({apply_res.inserted_rows} inserted, {apply_res.updated_rows} updated)."
                    ),
                    request_id=request_id,
                    metadata={
                        "import_id": str(batch_record.id),
                        "source_version": batch_record.source_version,
                        "source_type": batch_record.source_type,
                        "checksum_sha256": batch_record.checksum_sha256,
                        "inserted_rows": apply_res.inserted_rows,
                        "updated_rows": apply_res.updated_rows,
                        "skipped_rows": apply_res.skipped_rows,
                        "update_strategy": strategy,
                    },
                )
            )

        embeddings_generated = 0
        if (
            payload.generate_embeddings
            and apply_res.affected_case_ids
            and self._settings.embedding_provider != "disabled"
        ):
            affected_set = set(apply_res.affected_case_ids)
            to_embed = [c for c in parsed.cases if c.historical_case_id in affected_set]
            embeddings_generated = await self._embed_historical_cases(
                to_embed,
                actor_id=actor_id,
                request_id=request_id,
            )

        _import_logger.info(
            "Historical dataset imported",
            extra={
                "context": {
                    "source_version": payload.source_version.strip(),
                    "inserted_rows": apply_res.inserted_rows,
                    "updated_rows": apply_res.updated_rows,
                    "embeddings_generated": embeddings_generated,
                }
            },
        )
        return HistoricalImportSummary(
            dry_run=False,
            valid=True,
            source_version=payload.source_version.strip(),
            source_type=parsed.dominant_source_type,
            checksum_sha256=parsed.checksum_sha256,
            total_rows=parsed.total_rows,
            inserted_rows=apply_res.inserted_rows,
            updated_rows=apply_res.updated_rows,
            skipped_rows=apply_res.skipped_rows,
            embeddings_generated=embeddings_generated,
            idempotent_replay=False,
            errors=[],
        )

    @staticmethod
    def _historical_embedding_input(case: HistoricalCaseRecord) -> str:
        loc_parts = " ".join(p for p in (case.locality, case.landmark, case.jurisdiction) if p)
        sub = case.subcategory_code or ""
        return f"{case.category_code} {sub} {case.summary} {case.description} {loc_parts}"

    async def _embed_historical_cases(
        self,
        cases: list[HistoricalCaseRecord],
        *,
        actor_id: str,
        request_id: str | None,
    ) -> int:
        if not cases:
            return 0
        texts = [self._historical_embedding_input(c) for c in cases]
        batch_res = await self._embedding_service.generate_batch(
            texts,
            actor_id=actor_id,
            request_id=request_id,
        )
        now = self._clock.now_utc()
        upserts = [
            VectorEmbeddingUpsert(
                target_id=case.historical_case_id,
                vector=batch_res.vectors[idx],
                embedding_model=batch_res.model,
                embedding_dimensions=batch_res.dimensions,
                content_hash=case.content_hash,
                updated_at=now,
            )
            for idx, case in enumerate(cases)
        ]
        return await self._repo.upsert_historical_embeddings(upserts)

    async def rebuild_embeddings(
        self,
        request: EmbeddingRebuildRequest,
        *,
        actor_id: str,
        request_id: str | None = None,
    ) -> EmbeddingRebuildResponse:
        """Incrementally sync or force-rebuild embeddings for historical and complaint stores."""
        self._embedding_service.validate_compatible_dimensions()
        execution_id = uuid4()
        now = self._clock.now_utc()
        expected_model = self._embedding_service.model_name
        reused_count = 0
        rebuilt_count = 0
        hist_processed = 0
        comp_processed = 0

        if request.target in {"all", "historical"}:
            existing_hashes = await self._repo.get_historical_embedding_hashes()
            offset = 0
            page_size = 200
            to_rebuild: list[HistoricalCaseRecord] = []
            while True:
                batch = await self._repo.list_historical_cases(limit=page_size, offset=offset)
                if not batch:
                    break
                for case in batch:
                    hist_processed += 1
                    existing_meta = existing_hashes.get(case.historical_case_id)
                    if (
                        not request.force_rebuild
                        and existing_meta is not None
                        and existing_meta[0] == case.content_hash
                        and existing_meta[1] == expected_model
                    ):
                        reused_count += 1
                    else:
                        to_rebuild.append(case)
                offset += len(batch)
                if len(batch) < page_size:
                    break
            if to_rebuild:
                rebuilt_count += await self._embed_historical_cases(
                    to_rebuild,
                    actor_id=actor_id,
                    request_id=request_id,
                )

        if request.target in {"all", "complaints"}:
            offset = 0
            page_size = 200
            while True:
                comp_batch = await self._repo.list_complaints_for_indexing(
                    limit=page_size,
                    offset=offset,
                )
                if not comp_batch:
                    break
                need_embed: list[tuple[str, str, str]] = []
                for comp in comp_batch:
                    comp_processed += 1
                    c_text = f"{comp.category_code} {comp.description} {comp.location}"
                    c_hash = compute_content_hash(c_text)
                    existing = await self._repo.get_complaint_embedding(comp.complaint_id)
                    if (
                        not request.force_rebuild
                        and existing is not None
                        and existing[1] == expected_model
                        and existing[2] == c_hash
                    ):
                        reused_count += 1
                    else:
                        need_embed.append((comp.complaint_id, c_text, c_hash))
                if need_embed:
                    gen = await self._embedding_service.generate_batch(
                        [item[1] for item in need_embed],
                        actor_id=actor_id,
                        request_id=request_id,
                    )
                    upserts = [
                        VectorEmbeddingUpsert(
                            target_id=need_embed[idx][0],
                            vector=gen.vectors[idx],
                            embedding_model=gen.model,
                            embedding_dimensions=gen.dimensions,
                            content_hash=need_embed[idx][2],
                            updated_at=now,
                        )
                        for idx in range(len(need_embed))
                    ]
                    rebuilt_count += await self._repo.upsert_complaint_embeddings(upserts)
                offset += len(comp_batch)
                if len(comp_batch) < page_size:
                    break

        await self._audit_sink.record(
            AuditEntry(
                actor_type=ActorType.USER,
                actor_id=actor_id,
                action="embeddings_rebuilt",
                timestamp=now,
                component_id="historical_import_service",
                reason=(
                    f"Synchronized vector embeddings (target={request.target}, "
                    f"force={request.force_rebuild})."
                ),
                request_id=request_id,
                metadata={
                    "execution_id": str(execution_id),
                    "target": request.target,
                    "force_rebuild": request.force_rebuild,
                    "model": expected_model,
                    "reused_count": reused_count,
                    "rebuilt_count": rebuilt_count,
                },
            )
        )
        return EmbeddingRebuildResponse(
            execution_id=execution_id,
            provider=self._embedding_service.provider_name,
            model=expected_model,
            dimensions=self._embedding_service.dimensions,
            historical_processed=hist_processed,
            complaints_processed=comp_processed,
            reused_count=reused_count,
            rebuilt_count=rebuilt_count,
            completed_at=now,
        )

    async def get_embedding_status(self) -> EmbeddingStatusResponse:
        """Return safe operational vector coverage counts without raw embedding data."""
        (
            hist_total,
            hist_emb,
            comp_total,
            comp_emb,
            mismatch,
        ) = await self._repo.get_embedding_coverage(
            expected_model=self._embedding_service.model_name
        )
        return EmbeddingStatusResponse(
            provider=self._embedding_service.provider_name,
            model=self._embedding_service.model_name,
            configured_dimensions=self._embedding_service.dimensions,
            schema_dimensions=self._schema_dimensions,
            historical_cases_total=hist_total,
            historical_cases_embedded=hist_emb,
            complaints_total=comp_total,
            complaints_embedded=comp_emb,
            model_mismatch_count=mismatch,
        )

    async def list_imports(
        self, *, limit: int = 50, offset: int = 0
    ) -> HistoricalImportListResponse:
        if limit < 1 or limit > 200 or offset < 0:
            raise ValidationAppError(
                "Pagination bounds must satisfy 1 <= limit <= 200, offset >= 0."
            )
        rows = await self._repo.list_imports(limit=limit + 1, offset=offset)
        has_more = len(rows) > limit
        items = [HistoricalImportRecordResponse.from_record(r) for r in rows[:limit]]
        return HistoricalImportListResponse(
            items=items,
            limit=limit,
            offset=offset,
            has_more=has_more,
        )

    async def list_cases(
        self,
        *,
        category_code: str | None = None,
        jurisdiction: str | None = None,
        resolution_status: ResolutionStatus | None = None,
        department_code: str | None = None,
        limit: int = 50,
        offset: int = 0,
    ) -> HistoricalCaseListResponse:
        if limit < 1 or limit > 200 or offset < 0:
            raise ValidationAppError(
                "Pagination bounds must satisfy 1 <= limit <= 200, offset >= 0."
            )
        rows = await self._repo.list_historical_cases(
            category_code=category_code,
            jurisdiction=jurisdiction,
            resolution_status=resolution_status,
            department_code=department_code,
            limit=limit + 1,
            offset=offset,
        )
        has_more = len(rows) > limit
        items = [HistoricalCaseResponse.from_record(r) for r in rows[:limit]]
        return HistoricalCaseListResponse(
            items=items,
            limit=limit,
            offset=offset,
            has_more=has_more,
        )

    async def get_case_detail(
        self,
        historical_case_id: str,
        *,
        caller_department_code: str | None = None,
    ) -> HistoricalCaseResponse:
        rec = await self._repo.get_historical_case(historical_case_id)
        if rec is None:
            raise NotFoundError(f"Historical case '{historical_case_id}' was not found.")
        if caller_department_code and (
            not rec.department_code
            or rec.department_code.strip().lower() != caller_department_code.strip().lower()
        ):
            from app.core.errors import AuthorizationError

            raise AuthorizationError(
                "Historical case belongs to a different department outside your assigned scope."
            )
        return HistoricalCaseResponse.from_record(rec)
