# Architecture

## 1. Overview

```text
Citizen: web, Telegram, WhatsApp        Staff: officer, supervisor, admin
              |                                       |
              v                                       v
        Channel adapters                      Next.js portal
              \_______________  ______________________/
                              \/
                        FastAPI  /api/v1
      +---------------+---------------+----------------+
      |  AI triage    |  Policy       |  Case workflow |
      |  (LangGraph)  |  engine       |  services      |
      +---------------+---------------+----------------+
      |  Case memory, duplicates, SLA prediction        |
      +--------------------------------------------------+
                              |
              PostgreSQL + pgvector  <---  Worker
```

One backend serves all channels. The worker is a second process on the same code.

## 2. Execution rule

**AI recommends, the policy engine evaluates, an authorised service executes.** AI code has no path that writes a status, a department or a closure.

## 3. Components

| Component | Location (`backend/app/`) | Responsibility |
|---|---|---|
| API | `api/` | Routes, roles, dependency wiring (`container.py`) |
| Channels | `channels/` | Turn chat messages into one common format; `UnifiedChannelIntakeService` |
| AI triage | `ai/` | Workflow, providers, prompts, output checks |
| Policy | `policy/`, `services/policy_service.py` | Fixed rules, stored decisions |
| Complaints | `services/complaint_service.py` | Create, look up, category list |
| Workflow | `services/complaint_workflow_service.py` | Assign, clarify, propose, confirm, dispute, escalate |
| Master data | `master_data/`, `services/master_data_service.py` | Official file adapter, CSV checks, import |
| Case memory | `historical/`, `embeddings/` | Past cases, vectors, duplicates, incidents |
| Prediction | `prediction/` | SLA risk, trends, workload, recommendations |
| Notifications | `notifications/` | In-app, Telegram, WhatsApp; retries |
| Live updates | `realtime/` | Server-sent events and WebSocket |
| Observability | `services/observability_service.py`, `infrastructure/observability.py` | Step records, optional Langfuse export |
| Worker | `worker.py` | Retries, recommendation refresh, heartbeat |

Dependencies point inward: `api` and `channels` use services, services use `interfaces`, and `infrastructure` implements them with PostgreSQL or memory.

The frontend (`frontend/src/`) has the pages in `app/`, shared parts in `components/`, and the API client, session and live updates in `lib/`.

## 4. Main flows

### New complaint

1. The citizen writes text. `POST /ai/triage` returns a suggested draft. No complaint exists yet.
2. The citizen corrects and confirms. `POST /complaints` creates it.
3. In the same transaction the policy engine stores a decision with the selected department. The case appears in that department's queue. `assigned_department_code` stays empty until staff assign it.
4. An event and a notification go out.

### Work and closure

1. The officer opens the case. Similar cases, duplicates and SLA risk are read-only advice.
2. The officer proposes a fix.
3. The citizen confirms or disputes. A dispute reopens the case.
4. A sensitive case also needs supervisor sign-off.

### Master data

`datasets/official/*.csv` to the adapter, to `MasterDataService` and `HistoricalImportService`, to PostgreSQL. The admin page uses the same services. Triage reads the active categories on each run, so new data takes effect at once.

## 5. Trust boundaries

| Boundary | Control |
|---|---|
| Browser to API | Signed token, role check, department or owner check |
| Chat provider to API | Secret header (Telegram) or HMAC signature (WhatsApp), repeat check |
| API to AI provider | Text only, timeout, limited retries, output checked before use |
| Past cases into AI or staff views | Treated as data, cleaned, sensitive text hidden |
| Model files | Checksum before loading |
| Application to audit tables | Insert only; triggers refuse changes |

Citizens authenticate with a one-time code tied to one complaint. Staff use demo login in development and an external token in production. Details are in [SECURITY.md](SECURITY.md).

## 6. Data

Tables are in [DB-SCHEMA.md](DB-SCHEMA.md). Points that shape the design:

- Policy decisions and complaint creation share one transaction.
- Database locks keep incident linking and assignment safe when two people act at once.
- Vectors have a fixed size of 384. Changing the embedding model means rebuilding them (`POST /admin/embeddings/rebuild`).
- `PERSISTENCE_BACKEND=memory` exists for tests and is refused in production.

## 7. Integrations

| Integration | State |
|---|---|
| AI model, `openai_compatible` | Code ready, needs a key |
| Embedding model | Code ready, needs a key and 384 dimensions |
| Telegram | Code ready, not registered; WhatsApp replaces it |
| WhatsApp Cloud API | Code ready, needs a number and Meta credentials |
| Langfuse | Code ready, off |
| Department webhooks | Address stored, no sender |
| Email, SMS | Not built |

## 8. Deployment shape

Four services: PostgreSQL, backend, worker, frontend. `docker-compose.yml` describes them, but the images have not been built or started yet. The backend needs a normal server or container host. It cannot run on Cloudflare Workers because of native ML libraries and long connections. See [DEPLOYMENT.md](DEPLOYMENT.md).

Run one API process for now. Live-update events and rate limits are kept in its memory.

## 9. Diagrams

| File | Shows |
|---|---|
| [01-overall-architecture](diagrams/01-overall-architecture.mmd) | Components |
| [02-grievance-lifecycle](diagrams/02-grievance-lifecycle.mmd) | Sequence from report to closure |
| [03-multi-agent-ai-flow](diagrams/03-multi-agent-ai-flow.mmd) | AI workflow |
| [04-deterministic-policy](diagrams/04-deterministic-policy.mmd) | Policy checks |
| [05-department-routing](diagrams/05-department-routing.mmd) | Routing |
| [06-resolution-confirmation-lifecycle](diagrams/06-resolution-confirmation-lifecycle.mmd) | Complaint states |
