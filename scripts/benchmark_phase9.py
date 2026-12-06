"""Reproducible Phase 9 Performance, Failure-Injection, and pg_dump/pg_restore Rehearsal."""

from __future__ import annotations

import asyncio
import ctypes
import json
import math
import os
import platform
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from typing import Any

import httpx
from alembic.config import Config
from pgserver.postgres_server import get_server
from pydantic import SecretStr
from sqlalchemy import text
from sqlalchemy.engine.url import make_url

from alembic import command

REPO_ROOT = Path(__file__).resolve().parents[1]
BACKEND_DIR = REPO_ROOT / "backend"
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

from app.api.container import build_default_container  # noqa: E402
from app.core.config import Settings  # noqa: E402
from app.main import create_app  # noqa: E402
from app.schemas.historical import HistoricalImportRequest  # noqa: E402
from app.schemas.master_data import MasterDataImportRequest  # noqa: E402


def _discover_pg_bin_dir() -> Path | None:
    import pgserver

    candidate = Path(pgserver.__file__).resolve().parent / "pginstall" / "bin"
    if candidate.exists():
        return candidate
    found = shutil.which("pg_dump")
    return Path(found).parent if found else None


def _pg_tool(name: str) -> str:
    suffix = ".exe" if os.name == "nt" else ""
    if PG_BIN_DIR is not None:
        candidate = PG_BIN_DIR / f"{name}{suffix}"
        if candidate.exists():
            return str(candidate)
    return shutil.which(name) or f"{name}{suffix}"


HIST_CSV = REPO_ROOT / "datasets" / "mock_grievance_history.csv"
PG_BIN_DIR = _discover_pg_bin_dir()


class _MemoryStatusEx(ctypes.Structure):
    _fields_ = [
        ("dwLength", ctypes.c_ulong),
        ("dwMemoryLoad", ctypes.c_ulong),
        ("ullTotalPhys", ctypes.c_ulonglong),
        ("ullAvailPhys", ctypes.c_ulonglong),
        ("ullTotalPageFile", ctypes.c_ulonglong),
        ("ullAvailPageFile", ctypes.c_ulonglong),
        ("ullTotalVirtual", ctypes.c_ulonglong),
        ("ullAvailVirtual", ctypes.c_ulonglong),
        ("ullAvailExtendedVirtual", ctypes.c_ulonglong),
    ]


def _hardware_info() -> dict[str, Any]:
    total_ram_gb: float | None = None
    if os.name == "nt":
        stat = _MemoryStatusEx()
        stat.dwLength = ctypes.sizeof(_MemoryStatusEx)
        if ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(stat)):  # type: ignore[attr-defined]
            total_ram_gb = round(stat.ullTotalPhys / (1024**3), 2)
    return {
        "os": platform.platform(),
        "python": platform.python_version(),
        "cpu_logical_cores": os.cpu_count(),
        "ram_gb": total_ram_gb,
    }


def _percentile(sorted_vals: list[float], pct: float) -> float:
    if not sorted_vals:
        return 0.0
    k = (len(sorted_vals) - 1) * (pct / 100.0)
    f = math.floor(k)
    c = math.ceil(k)
    if f == c:
        return round(sorted_vals[int(k)], 2)
    return round(sorted_vals[f] * (c - k) + sorted_vals[c] * (k - f), 2)


def _summarize(latencies_ms: list[float], errors: int) -> dict[str, Any]:
    ordered = sorted(latencies_ms)
    return {
        "n": len(ordered),
        "errors": errors,
        "min_ms": round(ordered[0], 2) if ordered else 0.0,
        "p50_ms": _percentile(ordered, 50.0),
        "p95_ms": _percentile(ordered, 95.0),
        "p99_ms": _percentile(ordered, 99.0),
        "max_ms": round(ordered[-1], 2) if ordered else 0.0,
        "mean_ms": round(sum(ordered) / len(ordered), 2) if ordered else 0.0,
    }


def _to_libpq_uri(sqlalchemy_uri: str, *, database: str | None = None) -> str:
    parsed = make_url(sqlalchemy_uri)
    if database is not None:
        parsed = parsed.set(database=database)
    parsed = parsed.set(drivername="postgresql")
    return parsed.render_as_string(hide_password=False)


def _make_alembic_cfg(dsn: str) -> Config:
    cfg = Config(str(BACKEND_DIR / "alembic.ini"))
    cfg.set_main_option("script_location", str(BACKEND_DIR / "alembic"))
    cfg.set_main_option("sqlalchemy.url", dsn)
    return cfg


async def _measure(
    n: int,
    fn: Any,
) -> dict[str, Any]:
    latencies: list[float] = []
    errors = 0
    for i in range(n):
        t0 = time.perf_counter()
        ok = await fn(i)
        elapsed_ms = (time.perf_counter() - t0) * 1000.0
        latencies.append(elapsed_ms)
        if not ok:
            errors += 1
    return _summarize(latencies, errors)


async def run_all() -> dict[str, Any]:
    """Execute migration, latency, concurrency, outage, and backup/restore benchmarks."""
    results: dict[str, Any] = {
        "environment": _hardware_info(),
        "benchmarks": {},
        "concurrency": {},
        "failure_injection": {},
        "backup_restore_rehearsal": {},
    }

    with tempfile.TemporaryDirectory(prefix="hf_p9_bench_") as tmp_str:
        tmp_dir = Path(tmp_str)
        src_srv = get_server(str(tmp_dir / "pg_src"))
        restore_srv = get_server(str(tmp_dir / "pg_restore_target"))
        try:
            src_uri = src_srv.get_uri()
            dst_base_uri = restore_srv.get_uri()

            # 1. Measure cold clean migration through 0007_phase9_security
            t_mig0 = time.perf_counter()
            await asyncio.to_thread(command.upgrade, _make_alembic_cfg(src_uri), "head")
            migration_seconds = round(time.perf_counter() - t_mig0, 3)

            settings = Settings.for_testing(
                database_url=src_uri,
                persistence_backend="postgres",
                database_pool_size=5,
                database_max_overflow=5,
                auth_signing_secret=SecretStr("phase9-benchmark-signing-secret-min-32chars"),
                auth_demo_accounts_enabled=True,
                auth_demo_password=SecretStr("bench-pass"),
                rate_limit_enabled=False,
                ai_provider="mock",
                embedding_provider="mock",
                whatsapp_provider="mock",
                prediction_enabled=True,
                prediction_min_historical_samples=5,
                prediction_min_department_samples=5,
            )
            container = build_default_container(settings)
            if container.database_manager is not None:
                container.database_manager.initialize()

            # Seed master data + historical corpus
            depts_csv = (
                "department_code,department_name,description,jurisdiction,taluka,is_active\n"
                "hostel,Hostel Administration,Hostel utilities,Pune District,Haveli,true\n"
                "facilities,Campus Facilities,Electrical and civil,Pune District,Haveli,true\n"
            )
            cats_csv = (
                "category_code,category_name,subcategory_code,subcategory_name,department_code,"
                "description,is_sensitive,requires_identity_hiding,requires_human_review,"
                "auto_resolution_allowed,default_sla_days,is_active\n"
                "hostel_dining,Hostel & Dining,water_supply,Water Supply,hostel,"
                "Hostel utilities,false,false,false,false,5,true\n"
            )
            map_csv = (
                "category_code,subcategory_code,department_code,jurisdiction,taluka,priority,"
                "is_primary,is_active\n"
                "hostel_dining,water_supply,hostel,Pune District,Haveli,1,true,true\n"
            )
            await container.master_data_service.validate_or_import(
                MasterDataImportRequest(
                    categories_csv=cats_csv,
                    departments_csv=depts_csv,
                    mappings_csv=map_csv,
                    source_version="bench-v1",
                    dry_run=False,
                ),
                actor_id="ADM-BENCH",
            )
            lines = HIST_CSV.read_text(encoding="utf-8").splitlines()
            await container.historical_import_service.validate_or_import(
                HistoricalImportRequest(
                    csv_content="\n".join(lines[:160]) + "\n",
                    source_version="bench-hist-v1",
                    generate_embeddings=True,
                ),
                actor_id="ADM-BENCH",
                dry_run=False,
            )

            app = create_app(settings=settings, container=container)
            async with httpx.AsyncClient(
                transport=httpx.ASGITransport(app=app),
                base_url="http://benchmark.local",
            ) as client:
                login = await client.post(
                    "/api/v1/auth/login",
                    json={"username": "officer", "password": "bench-pass"},
                )
                tok = login.json()["access_token"]
                headers = {"Authorization": f"Bearer {tok}"}

                # Warmup one write & prediction
                w0 = await client.post(
                    "/api/v1/complaints",
                    headers=headers,
                    json={
                        "originating_channel": "web",
                        "channel_user_ref": "bench-seed",
                        "language": "en",
                        "category_code": "hostel_dining",
                        "description": "Warmup water pipe leak in Hostel Block A.",
                        "location": "Hostel Block A",
                        "urgency": "high",
                        "confirmed_by_submitter": True,
                    },
                )
                sample_cid = w0.json()["complaint_id"]
                created_cids = [sample_cid]

                results["benchmarks"]["migration_seconds"] = migration_seconds
                results["benchmarks"]["health_liveness"] = await _measure(
                    30, lambda _i: _check_get(client, "/api/v1/health")
                )
                results["benchmarks"]["health_ready"] = await _measure(
                    30, lambda _i: _check_get(client, "/api/v1/health/ready")
                )

                async def _create_one(idx: int) -> bool:
                    r = await client.post(
                        "/api/v1/complaints",
                        headers=headers,
                        json={
                            "originating_channel": "web",
                            "channel_user_ref": f"bench-stu-{idx}",
                            "language": "en",
                            "category_code": "hostel_dining",
                            "description": f"Benchmark hostel water supply grievance number {idx}.",
                            "location": "Hostel Block A",
                            "urgency": "normal",
                            "confirmed_by_submitter": True,
                        },
                    )
                    if r.status_code == 201:
                        created_cids.append(r.json()["complaint_id"])
                        return True
                    return False

                results["benchmarks"]["create_complaint"] = await _measure(30, _create_one)
                results["benchmarks"]["staff_queue"] = await _measure(
                    30, lambda _i: _check_get(client, "/api/v1/staff/complaints", headers=headers)
                )
                results["benchmarks"]["historical_rag_search"] = await _measure(
                    30,
                    lambda _i: _check_post(
                        client,
                        "/api/v1/historical/search",
                        {"query_text": "Hostel water pipe outage Block A"},
                        headers=headers,
                    ),
                )
                results["benchmarks"]["duplicate_check"] = await _measure(
                    30,
                    lambda _i: _check_post(
                        client,
                        f"/api/v1/complaints/{sample_cid}/duplicate-check",
                        {"locality": "Hostel Block A", "top_k": 5},
                        headers=headers,
                    ),
                )
                results["benchmarks"]["sla_prediction"] = await _measure(
                    30,
                    lambda _i: _check_get(
                        client,
                        f"/api/v1/complaints/{sample_cid}/prediction",
                        headers=headers,
                    ),
                )

                # Concurrency burst (40 simultaneous read/write requests on pool size 5)
                sem = asyncio.Semaphore(20)

                async def _concurrent_op(idx: int) -> tuple[bool, float]:
                    async with sem:
                        t0 = time.perf_counter()
                        if idx % 2 == 0:
                            ok = await _check_get(
                                client, f"/api/v1/staff/complaints/{sample_cid}", headers=headers
                            )
                        else:
                            ok = await _check_get(
                                client, "/api/v1/staff/complaints?limit=20", headers=headers
                            )
                        return ok, (time.perf_counter() - t0) * 1000.0

                t_conc0 = time.perf_counter()
                conc_out = await asyncio.gather(*(_concurrent_op(i) for i in range(40)))
                conc_wall_s = max(time.perf_counter() - t_conc0, 0.001)
                conc_lat = [lat for _, lat in conc_out]
                conc_errs = sum(1 for ok, _ in conc_out if not ok)
                results["concurrency"] = {
                    "requests": 40,
                    "concurrency_limit": 20,
                    "pool_size": 5,
                    "wall_seconds": round(conc_wall_s, 3),
                    "throughput_rps": round(40.0 / conc_wall_s, 2),
                    **_summarize(conc_lat, conc_errs),
                }

            # 2. Failure Injection: unreachable DB port -> fail closed 503 with zero secret leak
            bad_settings = Settings.for_testing(
                database_url="postgresql+asyncpg://postgres:SecretBenchPw99@127.0.0.1:59997/hackfusion",
                persistence_backend="postgres",
                database_connect_timeout=0.5,
                auth_signing_secret=SecretStr("phase9-benchmark-signing-secret-min-32chars"),
            )
            bad_container = build_default_container(bad_settings)
            bad_app = create_app(settings=bad_settings, container=bad_container)
            async with httpx.AsyncClient(
                transport=httpx.ASGITransport(app=bad_app),
                base_url="http://outage.local",
            ) as bad_client:
                t_fail0 = time.perf_counter()
                r_live = await bad_client.get("/api/v1/health")
                r_ready = await bad_client.get("/api/v1/health/ready")
                r_eval = await bad_client.post(
                    "/api/v1/policy/evaluate",
                    headers=headers,
                    json={"category_code": "hostel_dining"},
                )
                results["failure_injection"] = {
                    "liveness_status": r_live.status_code,
                    "readiness_status": r_ready.status_code,
                    "fail_closed_elapsed_ms": round((time.perf_counter() - t_fail0) * 1000.0, 2),
                    "write_or_auth_safe_status": r_eval.status_code,
                    "secret_leaked": ("SecretBenchPw99" in r_ready.text or "59997" in r_ready.text),
                }
            await bad_container.aclose()

            # Capture exact source DB row counts before pg_dump
            if container.database_manager is None:
                raise RuntimeError("Source database_manager was not initialized.")
            tracked_tables = (
                "complaints",
                "audit_logs",
                "policy_decisions",
                "grievance_categories",
                "departments",
                "historical_cases",
                "historical_case_embeddings",
            )
            src_counts = await _count_rows(container.database_manager, tracked_tables)
            await container.aclose()

            # 3. Real pg_dump / pg_restore Disaster Recovery Rehearsal
            dump_file = tmp_dir / "hackfusion_phase9_backup.dump"
            src_libpq = _to_libpq_uri(src_uri)
            pg_dump_bin = _pg_tool("pg_dump")
            pg_restore_bin = _pg_tool("pg_restore")
            psql_bin = _pg_tool("psql")

            ver_proc = subprocess.run(  # noqa: S603
                [pg_dump_bin, "--version"],
                stdin=subprocess.DEVNULL,
                capture_output=True,
                text=True,
                timeout=15,
                check=True,
            )
            results["environment"]["postgresql"] = ver_proc.stdout.strip()

            t_dump0 = time.perf_counter()
            subprocess.run(  # noqa: S603
                [
                    pg_dump_bin,
                    "--format=custom",
                    "--no-owner",
                    "--no-privileges",
                    f"--file={dump_file}",
                    src_libpq,
                ],
                stdin=subprocess.DEVNULL,
                capture_output=True,
                text=True,
                timeout=60,
                check=True,
            )
            dump_seconds = round(time.perf_counter() - t_dump0, 3)

            # Prepare fresh destination database on separate pgserver cluster (NO alembic pre-run)
            dst_admin_libpq = _to_libpq_uri(dst_base_uri)
            subprocess.run(  # noqa: S603
                [
                    psql_bin,
                    "-v",
                    "ON_ERROR_STOP=1",
                    "-c",
                    "CREATE DATABASE hackfusion_restored;",
                    dst_admin_libpq,
                ],
                stdin=subprocess.DEVNULL,
                capture_output=True,
                text=True,
                timeout=30,
                check=True,
            )
            dst_restored_libpq = _to_libpq_uri(dst_base_uri, database="hackfusion_restored")

            t_res0 = time.perf_counter()
            restore_proc = subprocess.run(  # noqa: S603
                [
                    pg_restore_bin,
                    "--no-owner",
                    "--no-privileges",
                    "--exit-on-error",
                    f"--dbname={dst_restored_libpq}",
                    str(dump_file),
                ],
                stdin=subprocess.DEVNULL,
                capture_output=True,
                text=True,
                timeout=60,
                check=False,
            )
            restore_seconds = round(time.perf_counter() - t_res0, 3)
            if restore_proc.returncode != 0:
                raise RuntimeError(f"pg_restore failed cleanly: {restore_proc.stderr[:400]}")

            dst_sqla_uri = dst_restored_libpq.replace("postgresql://", "postgresql+asyncpg://", 1)
            res_settings = Settings.for_testing(
                database_url=dst_sqla_uri,
                persistence_backend="postgres",
                auth_signing_secret=SecretStr("phase9-benchmark-signing-secret-min-32chars"),
                auth_demo_accounts_enabled=True,
                auth_demo_password=SecretStr("bench-pass"),
            )
            res_container = build_default_container(res_settings)
            if res_container.database_manager is None:
                raise RuntimeError("Restored database_manager was not initialized.")
            res_container.database_manager.initialize()
            try:
                dst_counts = await _count_rows(res_container.database_manager, tracked_tables)
                async with res_container.database_manager.session_scope() as (sess, _):
                    # Verify immutable triggers survived restore cleanly
                    trig_cnt = (
                        await sess.execute(
                            text(
                                "SELECT COUNT(*) FROM pg_trigger WHERE NOT tgisinternal "
                                "AND tgname IN ("
                                "'trg_audit_logs_immutable', 'trg_policy_decisions_immutable'"
                                ")"
                            )
                        )
                    ).scalar_one()
                    # Attempted tamper must raise DB exception
                    tamper_blocked = False
                    try:
                        await sess.execute(text("DELETE FROM audit_logs"))
                    except Exception:
                        tamper_blocked = True
                restored_app = create_app(settings=res_settings, container=res_container)
                async with httpx.AsyncClient(
                    transport=httpx.ASGITransport(app=restored_app),
                    base_url="http://restored.local",
                ) as res_client:
                    tok2 = (
                        await res_client.post(
                            "/api/v1/auth/login",
                            json={"username": "officer", "password": "bench-pass"},
                        )
                    ).json()["access_token"]
                    got_c = await res_client.get(
                        f"/api/v1/staff/complaints/{sample_cid}",
                        headers={"Authorization": f"Bearer {tok2}"},
                    )
                    api_verified = (
                        got_c.status_code == 200 and got_c.json()["complaint_id"] == sample_cid
                    )
            finally:
                await res_container.aclose()

            results["backup_restore_rehearsal"] = {
                "dump_format": "custom (-Fc --no-owner --no-privileges)",
                "dump_bytes": dump_file.stat().st_size,
                "dump_seconds": dump_seconds,
                "restore_seconds": restore_seconds,
                "source_row_counts": src_counts,
                "restored_row_counts": dst_counts,
                "counts_match_exactly": src_counts == dst_counts,
                "immutable_triggers_present": trig_cnt,
                "audit_delete_blocked_after_restore": tamper_blocked,
                "restored_api_complaint_fetch_ok": api_verified,
            }
        finally:
            src_srv.cleanup()
            restore_srv.cleanup()

    return results


async def _check_get(
    client: httpx.AsyncClient,
    url: str,
    headers: dict[str, str] | None = None,
) -> bool:
    resp = await client.get(url, headers=headers)
    return resp.status_code == 200


async def _check_post(
    client: httpx.AsyncClient,
    url: str,
    body: dict[str, Any],
    headers: dict[str, str] | None = None,
) -> bool:
    resp = await client.post(url, json=body, headers=headers)
    return resp.status_code == 200


async def _count_rows(db_mgr: Any, tables: tuple[str, ...]) -> dict[str, int]:
    counts: dict[str, int] = {}
    async with db_mgr.session_scope() as (sess, _):
        for tbl in tables:
            val = (await sess.execute(text(f"SELECT COUNT(*) FROM {tbl}"))).scalar_one()  # noqa: S608
            counts[tbl] = int(val)
    return counts


if __name__ == "__main__":
    output = asyncio.run(run_all())
    out_file = BACKEND_DIR / ".pytest_cache" / "phase9_benchmark_results.json"
    out_file.parent.mkdir(parents=True, exist_ok=True)
    out_file.write_text(json.dumps(output, indent=2), encoding="utf-8")
    print(json.dumps(output, indent=2))
