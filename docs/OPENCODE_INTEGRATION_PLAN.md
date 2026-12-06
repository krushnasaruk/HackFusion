# HackFusion — OpenCode Multi-Agent Integration & Governance Plan

**Status:** Ready for OpenCode Agent Integration (Post-Phase 9 Prototype Milestone)  
**Lead Architecture & Review Layer:** Antigravity  

---

## 1. Repository Ownership & Architecture Summary

- **`backend/app/`:** FastAPI REST + SSE/WebSocket API (`api/v1/`), authoritative services (`services/`), deterministic policy engine (`policy/`), LangGraph/AI triage (`ai/`), pgvector RAG & duplicate/incident detection (`historical/`, `embeddings/`), ML SLA predictions (`prediction/`), multi-channel intake & adapters (`channels/`), unified notifications & worker (`notifications/`, `worker.py`), and repository implementations (`interfaces/`, `infrastructure/`, `database/`).
- **`frontend/src/`:** Next.js 15 App Router web portal (`app/login`, `app/track/*`, `app/dashboard/*`), auth/SSE context (`lib/auth.tsx`, `lib/sessionState.ts`), typed API client (`lib/api.ts`, `lib/types.ts`), and shell (`components/AppShell.tsx`).
- **`backend/alembic/`:** Authoritative PostgreSQL 16 + `pgvector` schema migrations (`0001` through `0008`).
- **`scripts/` & `datasets/`:** Reproducible synthetic datasets, ML training, channel simulation (`simulate_channels.py`), and PostgreSQL backup/latency benchmarking (`benchmark_phase9.py`).

---

## 2. Critical System Invariants (Non-Negotiable)

All OpenCode agents must preserve these invariants:
1. **Control Flow:** `AI recommends -> DeterministicPolicyEngine evaluates -> Authorized Backend Service executes`. LLMs must never directly close, reject, or expose sensitive complaints.
2. **Authoritative Services:** Never duplicate grievance business logic inside `channels/telegram/` or `channels/whatsapp/` or API routers; delegate through `UnifiedChannelIntakeService`, `ComplaintService`, `ComplaintWorkflowService`, and `UnifiedNotificationService`.
3. **Database Integrity:** Never modify historical Alembic migrations (`0001`–`0008`); always create new additive revisions. Never bypass `trg_audit_logs_immutable`, `trg_audit_logs_no_truncate`, or `trg_policy_decisions_*` outside isolated test teardown (`tests/integration/pg_reset.py`).
4. **Security & Isolation:** Enforce citizen `(complaint_id, channel, channel_user_ref)` challenge/session binding, department isolation on staff/historical/incident/analytics/notification/realtime queries, and fail-closed startup checks in `production`.

---

## 3. Specialized OpenCode Agent Roles & Boundaries

| Agent Role | Owned Paths | Tool Permissions | Prohibited Modifications |
|---|---|---|---|
| **Backend Engineering Agent** | `backend/app/api/`, `backend/app/services/`, `backend/app/channels/`, `backend/app/ai/`, `backend/app/historical/`, `backend/app/prediction/`, `backend/app/notifications/` | Read/Edit Python; run `pytest`, `ruff`, `mypy` | Must not alter `backend/app/policy/engine.py`, `backend/app/core/security.py`, or Alembic migrations without Security + DB agent co-review. |
| **Frontend Engineering Agent** | `frontend/src/`, `frontend/tests/` | Read/Edit TS/TSX; run `npm run lint`, `typecheck`, `test`, `build` | Must not weaken auth token storage, remove `disabled={submitting}` guards, or alter `backend/`. |
| **Database & Migration Agent** | `backend/alembic/versions/`, `backend/app/database/`, `backend/app/infrastructure/postgres_*.py` | Read/Edit SQL/SQLAlchemy; run `test_migrations.py`, `benchmark_phase9.py` | Never edit merged migrations `0001`–`0008`; never disable immutability/TRUNCATE triggers in app runtime. |
| **Testing & QA Agent** | `backend/tests/`, `frontend/tests/`, `scripts/simulate_channels.py` | Read/Write tests; execute full `pytest`, `ruff`, `mypy`, `npm` gates | Must not mock out DB constraints in integration suites or skip failing assertions. |
| **Security Review Agent** | Read-only across entire repo + `SECURITY_CHECKLIST.md`, `tests/**/test_*security*.py` | Read/Search; run security regression tests; veto authority on PRs | No direct feature edits; reviews all changes touching auth, policy, CORS/WS, CSV, or PII masking. |
| **Infrastructure & DevOps Agent** | `docker-compose.yml`, `backend/Dockerfile`, `frontend/Dockerfile`, `docs/DEPLOYMENT.md`, `.env.example`, `scripts/` | Read/Edit container & deployment configs; run Docker/CI validation | Must not commit real `.env` secrets or expose unauthenticated DB/internal ports. |
| **Lead Orchestration / Review Agent (Antigravity)** | Architecture docs, cross-cutting contracts, `reports/` | Full review, task assignment, gate verification, conflict resolution | Approves cross-boundary changes (API DTOs, schema + service changes) before integration. |

---

## 4. Handoff, Review, and Conflict-Resolution Rules

1. **Task Handoff Format:** Every delegated task must state: (a) objective, (b) exact owned file paths, (c) invariants to preserve, (d) required verification commands, and (e) expected outputs.
2. **Test Gates Before Handoff:**
   - Backend edits require `ruff check`, `ruff format --check`, `mypy app tests`, and targeted + full `pytest -v`.
   - Frontend edits require `npm run lint`, `npm run typecheck`, `npm run test`, and `npm run build`.
3. **Conflict Resolution:** When a feature touches both API schemas (`backend/app/schemas/`) and frontend DTOs (`frontend/src/lib/types.ts`), Antigravity freezes the API contract first, then assigns Backend + Database agents, followed by Frontend + QA agents.
4. **Human Oversight Boundaries:** Live credential provisioning (`.env` tokens/keys), public TLS/DNS setup, paid hosting activation, and Telegram/WhatsApp live webhook registration require explicit human execution and approval.
