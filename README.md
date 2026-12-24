# TakrarSetu

TakrarSetu ("complaint bridge") is an AI-assisted system for citizen complaints in Nanded district, built for the [HackFusion 4.0 problem statement](https://hackfusion.in/problem-statement). Citizens report a problem in Marathi, Hindi or English. The system prepares the complaint, finds the responsible department, warns officers about deadlines, and closes a case only when the citizen agrees.

> **AI recommends. A fixed policy decides. An authorised service acts.**

This is a hackathon prototype on synthetic data. It is not an official government service.

## What works today

| Capability | Today |
|---|---|
| Complaint in three languages, with a draft to confirm | Web form and chat channel |
| Official data: 30 categories, 20 departments, 800 past cases | Loaded from the organisers' files |
| Safety policy: sensitive cases always go to a person, identity is hidden | Yes |
| Similar past cases for officers | Yes |
| Duplicate groups where each complaint keeps its ID | Yes |
| Deadline risk and recurrence alerts | Yes, with an experimental model |
| Citizen confirms or disputes; a dispute reopens the case | Yes |
| Audit log of every AI decision, and a step-by-step view | Yes |

**Not built yet:** voice, web chat, AI-proposed resolution, calls to the mock webhooks, sentiment, severity and population in priority, public trace link. The order of work is in [progress.md](progress.md).

By default the AI, the embeddings and WhatsApp run on **mock providers**, so no key is needed. The mock AI matches keywords. Use a real model to judge results on new complaints.

## How it works

```mermaid
flowchart LR
    C["Citizen: web or chat"] --> T["AI triage: draft, category, place"]
    T --> OK{"Citizen confirms"}
    OK --> P["Policy engine: sensitive? confident? which department?"]
    P -->|Routine| D["Department officer"]
    P -->|Sensitive or unsure| H["Human review"]
    H --> D
    D --> R["Proposed fix"]
    R --> Q{"Citizen: is it fixed?"}
    Q -->|Yes| Z["Resolved"]
    Q -->|No| D
```

More diagrams are in [docs/diagrams/](docs/diagrams/).

## Run it locally

You need Python 3.11+, Node.js 20+ and PostgreSQL 16+ with `pgvector`.

**1. Backend**

```bash
cd backend
python -m venv .venv
source .venv/bin/activate            # Windows: .venv\Scripts\Activate.ps1
pip install -r requirements-dev.txt
cp ../.env.example .env              # set DATABASE_URL, AUTH_SIGNING_SECRET
alembic upgrade head
python ../scripts/load_official_data.py
uvicorn app.main:app --host 127.0.0.1 --port 8000
```

**2. Worker** (optional, second terminal): `cd backend && python -m app.worker`

**3. Frontend**

```bash
cd frontend
npm install
npm run dev
```

Open http://localhost:3000. The API reference is at http://127.0.0.1:8000/docs.

### Demo accounts

For development only. Set `AUTH_DEMO_ACCOUNTS_ENABLED=true` and choose `AUTH_DEMO_PASSWORD` in `backend/.env`.

| Username | Role | Sees |
|---|---|---|
| `officer` | Officer | All departments |
| `officer_water` | Officer | Water Supply Department |
| `supervisor` | Supervisor | All departments |
| `supervisor_water` | Supervisor | Water Supply Department |
| `admin` | Admin | Data loading, policy, AI runs |

**Sign in without a password.** Set `AUTH_DEV_LOGIN_ENABLED=true` in `backend/.env` and run the site with `npm run dev`. The login page then shows one button for each role. Anyone who can reach the API can use any role while this is on, so keep it on your own computer. The API refuses to start with it outside development.

If you change roles often, you may see "Too many requests". Raise `RATE_LIMIT_REQUESTS_PER_MINUTE` in `backend/.env`.

Citizens sign in with a complaint ID and a one-time code sent to their chat channel. A first-time citizen cannot sign in on the web yet.

## Mock APIs and data

| Mock | What it does |
|---|---|
| AI provider `mock` | Finds category, place and urgency by keyword. Same input, same output |
| Embedding provider `mock` | Makes repeatable 384-number vectors |
| WhatsApp provider `mock` | Records messages, sends nothing |
| Department webhooks `mock://webhook/MOCK-WEBHOOK-D001` | Stored for each department. Nothing calls them yet |
| Contacts such as `demo-pwd@example.invalid` | Placeholders from the organisers. Never contacted |

The brief's suggested endpoints map to: `GET /api/v1/categories`, `GET /api/v1/departments`, `GET /api/v1/historical/cases`, `POST /api/v1/complaints`, `POST /api/v1/complaints/{id}/assign` and `/status`. `POST /work-orders` and a public audit-log endpoint are not built.

## Checks

```bash
cd backend && ruff check app tests ../scripts && mypy app && pytest -q
cd frontend && npm run lint && npm run typecheck && npm test && npm run build
```

## Project layout

```text
backend/app/        API, AI workflow, policy, services, channels
backend/alembic/    Database migrations
frontend/src/       Next.js portal
datasets/official/  The organisers' files, unchanged
scripts/            Data loader, model training, benchmarks
docs/               Specifications (start at docs/README.md)
```

## Contributing

Work on a branch, keep `.env` out of Git, add new migrations instead of editing old ones, and run the checks above. Rules for people and AI agents are in [AGENTS.md](AGENTS.md).
