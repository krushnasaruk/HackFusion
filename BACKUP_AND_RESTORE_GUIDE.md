# HackFusion — Backup and Restore Guide

## 1. Disaster Recovery Scope & Requirements

Every HackFusion PostgreSQL database contains:
- Institutional master data (`grievance_categories`, `departments`, `category_department_mappings`, `policy_versions`)
- Operational complaints, conversation state, communications, notifications, challenges, and worker heartbeats
- Immutable governance logs (`audit_logs`, `policy_decisions` protected by `trg_audit_logs_immutable` and `trg_policy_decisions_immutable`)
- `pgvector` HNSW embeddings (`historical_case_embeddings`, `complaint_embeddings`) and predictive runs (`predictive_model_runs`, `complaint_sla_predictions`, `proactive_recommendations`).

Both schema DDL (including `CREATE EXTENSION IF NOT EXISTS vector`, check constraints, and immutable triggers) and data MUST be preserved together.

---

## 2. Verified Backup Procedure (`pg_dump`)

Use PostgreSQL custom compressed format (`-Fc`) with `--no-owner --no-privileges` so backups restore cleanly across hosts or managed Postgres roles:

```bash
pg_dump \
  --format=custom \
  --no-owner \
  --no-privileges \
  --file="hackfusion_backup_$(date -u +%Y%m%dT%H%M%SZ).dump" \
  "$PG_LIBPQ_DSN"
```

> **Note:** Derive `$PG_LIBPQ_DSN` (`postgresql://...`) from `DATABASE_URL` by replacing `postgresql+asyncpg://` with `postgresql://`. Never commit dump files or pass inline passwords in shell history (`~/.pgpass` or `PGPASSWORD` env injection is preferred).

### Rehearsal Evidence (Executed Against Live Local PostgreSQL 16.2)

- **Tooling:** `pg_dump (PostgreSQL) 16.2` (`backend/.venv/site-packages/pgserver/pginstall/bin/pg_dump.exe`) via `scripts/benchmark_phase9.py`.
- **Backup Artifact:** `218,728 bytes` custom dump (`-Fc --no-owner --no-privileges`) completed in `0.219s`.
- **Target Cluster Restore (`pg_restore` into fresh empty `hackfusion_restored` DB, zero prior `alembic` runs):** Completed with exit code `0` (`--exit-on-error`) in `0.437s`.
- **100% Row Count Parity Verified (`counts_match_exactly: true`):**
  - `complaints`: `31` -> `31`
  - `audit_logs`: `206` -> `206`
  - `policy_decisions`: `31` -> `31`
  - `grievance_categories`: `1` -> `1`
  - `departments`: `2` -> `2`
  - `historical_cases`: `159` -> `159`
  - `historical_case_embeddings`: `159` -> `159`
- **Security & Runtime Post-Restore Checks:** Both `trg_audit_logs_immutable` and `trg_policy_decisions_immutable` triggers survived restore (`immutable_triggers_present: 2`), SQL `DELETE FROM audit_logs` was rejected by the database (`audit_delete_blocked_after_restore: true`), and a fresh HackFusion API container authenticated and retrieved restored complaint `HF-2026-...` (`200 OK`).

---

## 3. Clean Restore Runbook (`pg_restore`)

1. Provision a clean target PostgreSQL 16+ database with `pgvector` available:
   ```bash
   psql -v ON_ERROR_STOP=1 -c "CREATE DATABASE hackfusion_restored;" "$TARGET_ADMIN_LIBPQ_DSN"
   ```
2. Restore schema, extensions, triggers, indexes, sequences, and data:
   ```bash
   pg_restore \
     --no-owner \
     --no-privileges \
     --exit-on-error \
     --dbname="$TARGET_RESTORED_LIBPQ_DSN" \
     hackfusion_backup_YYYYMMDDTHHMMSSZ.dump
   ```
3. Re-apply least-privilege role grants (`REVOKE TRUNCATE, UPDATE, DELETE ON TABLE audit_logs, policy_decisions FROM hackfusion_app`).
4. Verify Alembic state matches repo head:
   ```bash
   cd backend
   alembic current
   ```
5. Point backend API + worker `DATABASE_URL` at the restored database and verify `GET /api/v1/health/ready` -> `200` plus sample read query and immutable trigger verification.

---

## 4. Recommended Schedule & Targets

- **Automated Daily Full Snapshot + PITR WAL Archiving** (managed via Supabase/cloud PostgreSQL or cron `pg_dump -Fc` encrypted with off-host object storage).
- **Recommended Production Targets:** RPO <= 15 minutes (with continuous WAL archiving) or <= 24 hours (daily snapshots); RTO <= 30 minutes (`0.437s` core DB restore time at current dataset scale; validate periodically as table size grows).
- **Quarterly Restore Drills:** Execute `scripts/benchmark_phase9.py` (or equivalent staging restore) and verify row counts + API boot.
