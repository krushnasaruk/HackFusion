# HackFusion

**AI-Powered Institutional Grievance Redressal, Deterministic Policy Governance & Multi-Agent Observatory**

[![Python 3.11+](https://img.shields.io/badge/Python-3.11%2B-3776AB?logo=python&logoColor=white)](https://www.python.org/)
[![FastAPI](https://img.shields.io/badge/FastAPI-0.115%2B-009688?logo=fastapi&logoColor=white)](https://fastapi.tiangolo.com/)
[![Next.js 15](https://img.shields.io/badge/Next.js-15-000000?logo=next.js&logoColor=white)](https://nextjs.org/)
[![PostgreSQL 16/17 + pgvector](https://img.shields.io/badge/PostgreSQL-17%20%2B%20pgvector-336791?logo=postgresql&logoColor=white)](https://github.com/pgvector/pgvector)
[![LangGraph](https://img.shields.io/badge/Orchestration-LangGraph-1C3C3C)](https://github.com/langchain-ai/langgraph)

> **Core Execution Rule:** **AI recommends → Deterministic policy evaluates → Authorized backend service executes.**

---

## 1. What Problem HackFusion Solves

Students and citizens in large institutions often face fragmented grievance channels—emails, paper forms, or unmonitored chat groups—with no clear routing, no SLA visibility, no audit trail, and no guarantee that a complaint was actually resolved before being marked closed.

HackFusion provides a single, auditable platform where grievances submitted over **Telegram** or the **Citizen Web Portal** (in **English, Hindi, or Marathi**) are structured by a multi-agent LangGraph pipeline, evaluated by a **deterministic policy engine**, routed to authorized **departmental officers**, monitored by **supervisors**, and **never closed without verified citizen confirmation**.

---

## 2. Why Traditional Institutional Grievance Systems Are Insufficient

- **Opaque routing:** Complaints get lost between departments or sit unassigned without SLA tracking.
- **Premature closure:** Staff can mark tickets "closed" without the citizen confirming the fix.
- **Unbounded AI risk:** Naive AI bots can hallucinate department assignments, auto-reject valid complaints, or leak sensitive reporter identities.
- **Zero observability:** Institutions cannot inspect why an AI classifier or routing step made a recommendation.

---

## 3. How HackFusion Solves the Problem

| Principle | Implementation in HackFusion |
|---|---|
| **Unified Multi-Channel Intake** | Telegram (`UnifiedChannelIntakeService`) and Web (`/track/new`) route through the exact same `ComplaintService` and `DeterministicPolicyEngine`. |
| **Deterministic Authority** | AI never writes directly to sensitive state. `DeterministicPolicyEngine` enforces sensitivity, identity hiding, human review, and department mapping. |
| **Mandatory Citizen Confirmation** | Officers propose resolutions (`propose-resolution`); only the authenticated complaint owner can confirm (`RESOLVED`) or dispute (`REOPENED`). Direct `RESOLVED`/`CLOSED` bypasses are rejected by the backend. |
| **Department Isolation & RBAC** | Officers and supervisors are scoped to their authorized `department_code`; sensitive cases require Supervisor/Admin sign-off. |
| **AI Operations Observatory** | Persisted, secret/PII-redacted execution traces (`ai_execution_traces`) visualize LangGraph, model, policy, and workflow spans in `/dashboard/observatory`. |

---

## 4. Key Features

- **Multilingual Intake (EN / HI / MR):** Guided Telegram bot and Citizen Web Portal with explicit review-and-confirm before submission.
- **5 Authoritative Citizen Categories:**
  1. `academic_support` — Academic & Classes
  2. `facilities_maintenance` — Facilities & Maintenance
  3. `hostel_dining` — Hostel & Dining
  4. `administration_records` — Administration & Records
  5. `other_general` — Other / General
- **Officer Workspace (`/dashboard`, `/dashboard/complaints`):** Assigned & departmental queues, search/filtering, investigation notes, citizen clarification requests, resolution proposals with evidence references, and escalations.
- **Supervisor Command (`/dashboard/supervisor`):** Department analytics, unassigned/pending-routing queue, officer assignment/reassignment, proactive SLA risk recommendations, and PSI model drift monitoring.
- **Admin Governance Console (`/dashboard/admin`):** Dry-run CSV validation and atomic import for departments, categories, and category-to-department mappings, plus policy version inspection.
- **AI Operations & Neural Network Observatory (`/dashboard/observatory`):** Interactive SVG topology graph, zoom/pan, search/type filter, live & historical execution replay, and agent handoff inspection.

---

## 5. End-to-End Workflow

```mermaid
sequenceDiagram
    actor Citizen
    participant Channel as Telegram / Web Portal
    participant AI as AITriageService (LangGraph)
    participant Policy as DeterministicPolicyEngine
    participant Service as ComplaintService & WorkflowService
    participant Staff as Officer / Supervisor

    Citizen->>Channel: Select language (EN / HI / MR) & describe grievance
    Channel->>AI: Run structured extraction & category proposal
    AI-->>Channel: Draft category, location, urgency & summary
    Citizen->>Channel: Explicitly confirm submission
    Channel->>Service: Submit confirmed grievance
    Service->>Policy: Evaluate sensitivity, human-review & dept mapping
    Policy-->>Service: PolicyDecision (immutable audit)
    Service-->>Citizen: Complaint ID (HF-YYYY-XXXXXXXX)
    Staff->>Service: Investigate, request clarification, or propose resolution
    Service-->>Citizen: Notification (Resolution Proposed)
    alt Citizen Confirms
        Citizen->>Service: Confirm resolution
        Service->>Service: Move to RESOLVED (or UNDER_REVIEW if sensitive/human-review)
    else Citizen Disputes
        Citizen->>Service: Dispute with reason
        Service->>Service: Reopen (REOPENED) & notify department
    end
```

---

## 6. Telegram Bot — Live Demonstration

HackFusion's Telegram bot (`@HackFusionOfficialBot`) connects directly to the FastAPI webhook endpoint (`/api/v1/channels/telegram/webhook`) and shares `UnifiedChannelIntakeService` and `UnifiedNotificationService` with the web portal.

Supported commands and flows:
- `/start` — Language selection (`EN` / `HI` / `MR`) and onboarding
- Guided grievance submission with category, location, summary, and explicit confirmation
- `/status <COMPLAINT_ID>` — Real-time status lookup scoped to the authenticated Telegram user
- `/triage`, `/help`, `/cancel` — Session-safe triage and cancellation without creating unintended records

> **Demonstration Videos:** No `.mp4` / `.mov` recording files are currently present in the repository root. Once Telegram demonstration recordings are added to the repository root, they can be linked directly from this section with preview thumbnails.

---

## 7. Citizen Web Portal (`/track`, `/track/new`, `/track/[complaintId]`)

- **Multilingual Submission (`/track/new`):** Supports English, Hindi, and Marathi, AI-assisted drafting via `/api/v1/ai/triage`, and an explicit confirmation review step before calling `POST /api/v1/complaints`.
- **Tracking & Verification (`/track/[complaintId]`):** Citizens view live status, respond to officer clarification requests, and confirm or dispute proposed resolutions.
- **Notification Preferences (`/track/preferences`):** Opt-in/opt-out channel notification controls.

---

## 8. Institutional Officer, Supervisor & Admin Workspaces

| Role | Primary Routes | Capabilities (Backend-Enforced) |
|---|---|---|
| **Officer** | `/dashboard`, `/dashboard/complaints`, `/dashboard/complaints/[complaintId]` | View department-scoped queue, accept & begin investigation, request clarification, add internal notes, propose resolution with evidence reference, escalate cases. |
| **Supervisor** | `/dashboard/supervisor`, `/dashboard/incidents` | Monitor department analytics & trends, assign/reassign complaints, review AI prioritization recommendations, monitor PSI drift & worker health, sign off on sensitive cases. |
| **Admin** | `/dashboard/admin`, `/dashboard/observatory` | Manage departments, categories, and CSV mappings (`/admin/master-data/validate`, `/import`), inspect policy versions, inspect AI Observatory execution traces. |

---

## 9. Multi-Agent AI Architecture & Observatory

HackFusion's `AITriageService` executes a 7-node LangGraph `StateGraph`:
1. `detect_language` — Detects `EN`, `HI`, or `MR`
2. `extract_grievance` — Extracts structured location, duration, and urgency hints
3. `classify_category` — Proposes one of the 5 authoritative categories with confidence
4. `validate_and_check_missing` — Checks required fields against configured bounds
5. `clarification` — Generates targeted follow-up prompts when details are missing
6. `generate_summary` — Produces a concise staff-facing summary
7. `policy_handoff` — Hands proposals to `DeterministicPolicyEngine` (never directly mutating complaint state)

Every execution emits sanitized spans (`ai_execution_traces`, migration `0009`) inspected in `/dashboard/observatory`. Raw citizen narratives, credentials, emails, and phone numbers are redacted at both service and repository write boundaries (`sanitize_trace_attributes`, `sanitize_error_detail`).

<details>
<summary>Architecture Diagrams (source files in <code>docs/diagrams/</code>)</summary>

- [01-overall-architecture.mmd](docs/diagrams/01-overall-architecture.mmd)
- [02-grievance-lifecycle.mmd](docs/diagrams/02-grievance-lifecycle.mmd)
- [03-multi-agent-ai-flow.mmd](docs/diagrams/03-multi-agent-ai-flow.mmd)
- [04-deterministic-policy.mmd](docs/diagrams/04-deterministic-policy.mmd)
- [05-department-routing.mmd](docs/diagrams/05-department-routing.mmd)
- [06-resolution-confirmation-lifecycle.mmd](docs/diagrams/06-resolution-confirmation-lifecycle.mmd)

```mermaid
flowchart LR
    subgraph Channels["Citizen Intake Channels"]
        TG["Telegram Bot"]
        WEB["Citizen Web Portal (/track/new)"]
    end
    subgraph Core["Authoritative Services"]
        UIS["UnifiedChannelIntakeService"]
        AIT["AITriageService (LangGraph)"]
        POL["DeterministicPolicyEngine"]
        CS["ComplaintService"]
        CWS["ComplaintWorkflowService"]
        OBS["ObservabilityService"]
    end
    DB[("PostgreSQL 17 + pgvector")]
    TG --> UIS --> CS
    WEB --> CS
    UIS --> AIT --> POL
    CS --> POL --> DB
    CWS --> DB
    AIT --> OBS --> DB
```

</details>

---

## 10. Database & Backend Architecture

- **Backend:** FastAPI, Python 3.11+, async SQLAlchemy Core (`asyncpg`), Alembic (`0001`–`0009`), Pydantic v2.
- **Database:** PostgreSQL 16/17 with `pgvector` (verified against Supabase PostgreSQL 17.12 + `pgvector` 0.8.2).
- **Authoritative Services:** `ComplaintService`, `ComplaintWorkflowService`, `PolicyService` + `DeterministicPolicyEngine`, `MasterDataService`, `UnifiedChannelIntakeService`, `UnifiedNotificationService`, `ObservabilityService`, `SLAPredictionService`, `PrioritizationService`, `IncidentService`.
- **Master-Data Configuration:** Institutional departments and category-to-department mappings are intentionally **not fabricated**. Until an Admin imports official CSVs via `/dashboard/admin` using the templates in [`docs/master_data_templates/`](docs/master_data_templates/), incoming grievances register cleanly in `awaiting_review` inside the unassigned/pending-routing queue.

---

## 11. Security & Privacy Principles

- **Fail-closed production TLS:** Production mode rejects missing, `disable`, or `allow` `DATABASE_SSL_MODE` values.
- **Mandatory Citizen Confirmation:** No officer, supervisor, admin, or generic `/status` call can transition a complaint to `RESOLVED` or `CLOSED` without a valid, un-disputed `citizen_resolution_confirmed_at`.
- **Monotonic Sensitivity & Human Review:** Once any policy decision marks a complaint `sensitive`, `requires_human_review`, or `identity_hiding_required`, subsequent evaluations cannot downgrade it; officers cannot invoke `/policy/evaluate` on existing `complaint_id`s.
- **Department Isolation & PII Masking:** Department-scoped staff cannot access other departments' complaints or global AI observability traces; citizen identifiers are masked in logs, traces, and staff views when required.

---

## 12. Technology Stack

- **Backend:** Python 3.11+, FastAPI, LangGraph, SQLAlchemy Core (async), asyncpg, Alembic, Pydantic, Ruff, Mypy, Pytest
- **Frontend:** Next.js 15, React, TypeScript (strict), Tailwind CSS, Lucide Icons, ESLint
- **Database & Vector Search:** PostgreSQL 16/17, `pgvector`
- **Channels & Observability:** Telegram Bot API, SSE realtime updates, Langfuse-compatible tracing + PostgreSQL `ai_execution_traces`

---

## 13. Local Development Setup

### Prerequisites
- Python 3.11+
- Node.js 20+
- PostgreSQL 16/17 with `pgvector` (or Supabase PostgreSQL Session Pooler URI)

### Backend Setup
```bash
cd backend
python -m venv .venv
# Windows PowerShell: .venv\Scripts\Activate.ps1
# Linux/macOS: source .venv/bin/activate
pip install -r requirements-dev.txt
cp ../.env.example .env   # Configure database URI, secrets, and optional Telegram/AI keys
alembic upgrade head
uvicorn app.main:app --host 127.0.0.1 --port 8000
```

In a separate terminal, start the background worker:
```bash
cd backend
python -m app.worker
```

### Frontend Setup
```bash
cd frontend
npm install
npm run dev
```

Open `http://localhost:3000` in your browser.

---

## 14. Testing Instructions

### Backend (Lint, Typecheck & Tests)
```bash
cd backend
ruff check app tests alembic ../scripts
mypy
pytest -q
```

### Frontend (Lint, Typecheck, Unit Tests & Production Build)
```bash
cd frontend
npm run lint
npm run typecheck
npm test
npm run build
```

---

## 15. Current Implementation Status & Roadmap

- **Implemented & Verified:**
  - Unified Telegram + Web multilingual (`EN`/`HI`/`MR`) intake, AI triage, deterministic policy evaluation, and Supabase PostgreSQL (`0001`–`0009`) persistence.
  - Officer, Supervisor, and Admin workspaces with department isolation, citizen resolution confirmation/dispute lifecycle, SLA/escalation prioritization, and AI Operations Observatory.
- **Requires Institutional Configuration Before Production Use:**
  - Official institutional departments, category-to-department CSV mappings (templates in `docs/master_data_templates/`), SLA thresholds, and production SSO/JWT/Telegram credentials.
- **Deferred / Planned:**
  - WhatsApp Business API activation (scaffolded, intentionally disabled).
  - Voice/audio grievance transcription.

---

## 16. Contributing

1. Work on a feature branch from the active development branch.
2. Keep `.env` and all credentials out of Git.
3. Ensure `ruff`, `mypy`, `pytest`, `eslint`, `tsc --noEmit`, and `next build` pass before opening a pull request.
4. Preserve migrations `0001`–`0009` (all new database changes must be additive).

---

## 17. License

No repository license file is currently committed. Contact the repository maintainer before redistributing or deploying externally.
