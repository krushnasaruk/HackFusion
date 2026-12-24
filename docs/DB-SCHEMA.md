# Database Schema

PostgreSQL 16 or newer with `pgvector`. Migrations are in `backend/alembic/versions/`, `0001` to `0009`. Never edit an applied migration; add a new one. This page describes the live schema after `0009`.

## 1. Relations

```text
departments <- category_department_mappings -> grievance_categories
categories <- complaints
complaints <- complaint_communications, complaint_embeddings, complaint_sla_predictions,
              duplicate_candidates, incident_complaints, notifications,
              citizen_verification_challenges, proactive_recommendations, webhook_events
incidents  <- incident_complaints, duplicate_candidates, proactive_recommendations
policy_versions <- policy_decisions
historical_cases <- historical_case_embeddings
```

`audit_logs`, `policy_decisions.complaint_id` and `ai_execution_traces` refer to complaints by ID without a foreign key, so audit records stand alone.

## 2. Master data

| Table | Purpose | Key columns |
|---|---|---|
| `grievance_categories` | Official category rows | `category_code`, `category_name`, `is_sensitive`, `requires_identity_hiding`, `requires_human_review`, `auto_resolution_allowed`, `default_sla_days`, `is_active`, `source_version` |
| `departments` | Official department directory | `department_code`, `department_name`, `jurisdiction`, `taluka`, `contact_channel_metadata`, `mock_webhook_endpoint` |
| `category_department_mappings` | Which department handles a category | `category_id`, `department_id`, `default_assignee`, `priority`, `is_primary` |
| `categories` | The category key that complaints point to. Official rows hold the English name here; Hindi and Marathi come from `app/models/category_labels.py` | `code`, `label_en`, `label_hi`, `label_mr` |

Rules in the database: a sensitive category must need human review and cannot allow automatic resolution; SLA is 1 to 365 days; one active primary department per category.

After loading the official files: 30 categories, 20 departments, 30 mappings.

## 3. Complaints

**`complaints`**

| Group | Columns |
|---|---|
| Identity | `id`, `complaint_id` (HF-YYYY-XXXXXXXX), `submission_idempotency_key` |
| Citizen | `channel`, `channel_user_key`, `channel_identity_verified`, `language` |
| Content | `category_code`, `category_label`, `description`, `location`, `urgency` |
| Work | `status`, `assigned_department_code`, `assigned_officer_id`, `assigned_at` |
| Resolution | `resolution_summary`, `resolution_proposed_by`, `resolution_proposed_at`, `citizen_resolution_confirmed_at` |
| Dispute | `dispute_count`, `last_disputed_at`, `last_dispute_reason` |
| Time | `created_at`, `updated_at` |

Status values: `awaiting_review`, `under_review`, `clarification_requested`, `resolution_proposed`, `resolved`, `reopened`, `closed`.

**`complaint_communications`**: messages and notes. `visibility` separates `staff_only` from `citizen_visible`.

**`conversation_sessions`**: unfinished chat drafts, with `expires_at`.

**`citizen_verification_challenges`**: one-time codes. Only a hash is stored, with attempt and expiry limits.

## 4. AI, policy and audit

| Table | Purpose | Notes |
|---|---|---|
| `policy_versions` | Policy settings by version | One active version |
| `policy_decisions` | Each decision with reasons | Cannot be changed, deleted or truncated |
| `audit_logs` | Every action: `actor_type`, `component_id`, `confidence`, `reason`, `metadata`, `created_at` | Cannot be changed, deleted or truncated |
| `ai_execution_traces` | One row for each AI step | `status` must be `running`, `completed`, `failed`, `skipped` or `awaiting_human` |

AI actions use `actor_type = 'ai_system'` in `audit_logs`.

## 5. History, duplicates and prediction

| Table | Purpose |
|---|---|
| `historical_cases` | Past cases. The original columns that have no own field stay in `raw_record` |
| `historical_case_embeddings`, `complaint_embeddings` | `vector(384)` with an HNSW cosine index |
| `historical_imports` | Each import with checksum and counts |
| `duplicate_candidates` | Pairs with score, signals and explanation |
| `incidents`, `incident_complaints` | Groups of related complaints. Each complaint keeps its row |
| `predictive_model_runs` | Model versions, metrics, file checksum |
| `complaint_sla_predictions` | Predicted breach risk for each complaint |
| `proactive_recommendations` | Suggested actions. The database requires human approval |

After loading the official files: 800 historical cases and 800 vectors.

## 6. Messages and operations

| Table | Purpose |
|---|---|
| `notifications` | Outgoing messages with retries and delivery status |
| `notification_preferences` | Channel choices for each citizen |
| `webhook_events` | Incoming messages, used to ignore repeats |
| `worker_heartbeats` | Shows whether the worker is alive |

## 7. Official file to table

| File | Table |
|---|---|
| `department_directory.csv` | `departments` |
| `grievance_category_master.csv` | `grievance_categories`, `category_department_mappings` |
| `mock_grievance_history.csv` | `historical_cases` |

The history file has no Devanagari text, so search with Hindi or Marathi complaints depends on a multilingual embedding model.

## 8. Planned additive migrations

| Change | For |
|---|---|
| `complaints.sentiment`, `severity`, `affected_population` | Officer view and priority |
| `complaints.taluka`, optional coordinates | Filters and hotspot map |
| `work_orders` | Mock work orders |
| `webhook_deliveries` | Outgoing webhook attempts and results |

Column names may change when the work starts.

## 9. Rules for changes

1. Additive only. Keep constraints and triggers.
2. Keep department isolation in every new query.
3. No raw personal data in audit, trace or prediction tables.
4. Test the migration up and down on an empty database (`tests/integration/test_migrations.py`).
