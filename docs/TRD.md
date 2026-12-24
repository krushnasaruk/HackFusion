# Technical Requirements

Read with [PRD.md](PRD.md) (what and why), [ARCHITECTURE.md](ARCHITECTURE.md) (components) and [DESIGN.md](DESIGN.md) (how the parts behave).

## 1. Stack

| Layer | Choice |
|---|---|
| Backend | Python 3.11+, FastAPI, Pydantic 2, SQLAlchemy 2 async, asyncpg |
| AI workflow | LangGraph |
| Prediction | scikit-learn, XGBoost |
| Database | PostgreSQL 16 or newer with `pgvector` |
| Frontend | Next.js 15, React 19, TypeScript strict, Tailwind CSS 4 |
| Migrations | Alembic, `0001` to `0009` applied and immutable |
| Channels | Web, Telegram, WhatsApp Cloud API |

## 2. Runtime parts

1. API server: `uvicorn app.main:app`.
2. Worker: `python -m app.worker`. Retries notifications and refreshes recommendations.
3. Frontend: Next.js.
4. PostgreSQL.

The API needs a long-running Python process with native ML libraries, server-sent events and WebSockets. It does not fit Cloudflare Workers. The frontend can be hosted on Cloudflare.

## 3. Data loading

`scripts/load_official_data.py` reads `datasets/official/*.csv`, converts them in `app/master_data/official_dataset.py`, and imports them through the same services the admin pages use, so validation and audit apply.

| Official field | Stored as |
|---|---|
| `category_id` C001 | `category_code` `c001` |
| `category` and `subcategory` | One name, "Water Supply: Pipeline leakage" |
| `responsible_department_id` D002 | `department_code` `d002` |
| `sensitive`, `identity_hiding`, `auto_resolution_allowed`, `sla_days` | Same policy fields, unchanged |
| `sensitive` = True or auto-resolution = False | `requires_human_review` = true |
| Submitted, In Progress | `pending` |
| Dates without a time | Midnight, UTC+05:30 |

Each sheet row has its own code because the flags differ inside one category. For example "Streetlight not working" is routine and "Exposed wire" is sensitive.

Loading twice is safe. Rows are updated in place. A new sheet with the same columns loads without a code change. A category that is removed from the sheet stays active until it is imported with `is_active=false`.

## 4. API

Base path `/api/v1`. JSON. Bearer token except health, metadata, login and webhooks.

| Area | Endpoints |
|---|---|
| Sign-in | `POST /auth/login`, `/auth/citizen/challenge`, `/auth/citizen/session` |
| AI | `POST /ai/triage` |
| Complaints | `POST /complaints`, `GET /complaints`, `GET /complaints/{id}`, `/related`, `/prediction`, `POST /duplicate-check` |
| Citizen actions | `/citizen/complaints/{id}`: `/clarify`, `/resolution/confirm`, `/resolution/dispute` |
| Staff views | `GET /staff/complaints`, `/staff/complaints/{id}`, `/staff/dashboard/summary` |
| Staff actions | `POST /complaints/{id}`: `/assign`, `/status`, `/notes`, `/request-clarification`, `/propose-resolution`, `/escalate` |
| Master data | `GET /categories`, `GET /departments`, `POST /admin/master-data/validate`, `/import` |
| History | `/historical/...`, `/admin/historical/...` |
| Incidents | `/incidents`, `/incidents/{id}/complaints`, `/incidents/{id}/risk` |
| Prediction | `/analytics/...`, `/recommendations/...` |
| Policy | `POST /policy/evaluate`, `GET /policy/decisions/{id}`, `/policy/versions` |
| Observability | `/observability/topology`, `/observability/executions`, `/observability/executions/{id}` |
| Live updates | `POST /realtime/ticket`, `GET /events/stream`, `WS /ws/events` |
| Operations | `/health`, `/health/ready`, `/ops/status` |

The interactive reference is at `/docs` on the running API.

Planned: `POST /work-orders` (mock), web chat turns, voice upload.

`GET /categories` returns `labels` with `en`, `hi` and `mr` for each category. A category without a translation returns the English text.

## 5. AI requirements

| Item | Requirement |
|---|---|
| Providers | `mock` (default, no key) or `openai_compatible` (`AI_API_KEY`, `AI_BASE_URL`, `AI_MODEL`) |
| Category choice | Only codes that exist in active master data. Any other answer is dropped and the case goes to review |
| Confidence | Below `POLICY_CONFIDENCE_THRESHOLD` (0.75) or missing: human review |
| Failure | Timeouts and errors fall back to manual intake. The complaint is not lost |
| Clarification | At most `AI_MAX_CLARIFICATIONS` questions, never the same one twice |
| Output safety | HTML, script, SQL and URL content in model output is rejected |
| Embeddings | 384 numbers per text. Mock by default. A real provider must return the same size |

The mock provider matches keywords. It is for development and offline demos. Unseen complaints in the final demo need a real provider.

## 6. Quality requirements

| Area | Requirement |
|---|---|
| Language | Every citizen-facing text in English, Hindi and Marathi |
| Accessibility | WCAG 2.2 AA, keyboard use, screen-reader labels |
| Privacy | See [SECURITY.md](SECURITY.md) |
| Reliability | Repeat requests with the same idempotency key create one complaint |
| Audit | `audit_logs` and `policy_decisions` cannot be changed or deleted |
| Speed | Triage under 5 seconds with a real model. Target, not measured |

## 7. Checks before merging

```bash
cd backend && ruff check app tests ../scripts && mypy app && pytest -q
cd frontend && npm run lint && npm run typecheck && npm test && npm run build
```

Integration tests start their own temporary PostgreSQL. Only synthetic data is used.

## 8. Technical work left

| Work | Notes |
|---|---|
| Real AI and embedding provider | `docker-compose.yml` passes `AI_API_KEY` and `AI_BASE_URL` only to the worker; the backend needs them too |
| AI-proposed resolution | Only when policy allows it, and the citizen confirms before closure |
| Webhook and work-order sender | Use `departments.mock_webhook_endpoint`; record every attempt |
| Sentiment, severity, affected population | New columns through a new migration |
| SLA model on the official history | 496 of 800 rows have a resolution date |
| Voice intake | Speech to text for Marathi, Hindi and English |
| Langfuse | Keys and a public project |
