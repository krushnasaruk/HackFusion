# HackFusion Synthetic Historical Grievance Dataset — Data Dictionary

> **IMPORTANT:** All records in `datasets/mock_grievance_history.csv` are **100% synthetic** and
> deterministically generated for Phase 6 historical retrieval, RAG grounding, and duplicate
> detection testing. They do not represent real citizen complaints, student identities, staff
> names, or government/institutional records.

## Generation Command

```powershell
python scripts/generate_mock_grievance_history.py
```

- **Default output:** `datasets/mock_grievance_history.csv`
- **Default record count:** `800` (`HIST-0001` through `HIST-0800`)
- **Fixed PRNG seed:** `20260601` (`random.Random(20260601)`)

## Column Schema

| Column | Type / Format | Required | Description & Synthetic Constraints |
|---|---|---|---|
| `historical_case_id` | String (`HIST-0001` .. `HIST-0800`) | Yes | Unique deterministic identifier for the synthetic historical record. |
| `category_code` | String slug (`synthetic_*`) | Yes | Synthetic category code (`synthetic_water_supply`, `synthetic_sanitation`, `synthetic_hostel_maintenance`, `synthetic_roads_infrastructure`, `synthetic_campus_safety`, `synthetic_academic_admin`). |
| `subcategory_code` | String slug | No | Synthetic subcategory identifier within `category_code`. |
| `description` | Text (synthetic) | Yes | Synthetic grievance description containing zero real PII, phone numbers, emails, or student IDs. |
| `summary` | Text (<= 500 chars) | Yes | Short synthetic issue summary. |
| `locality` | String | No | Synthetic campus or civic locality (e.g., `Hostel Block B`, `Central Library Square`, `East Residential Colony`). |
| `landmark` | String | No | Synthetic sub-location or landmark within `locality`. |
| `jurisdiction` | String | Yes | Synthetic district/zone name (`Synthetic Campus Zone`, `Synthetic District North`, `Synthetic District South`). |
| `taluka` | String | No | Synthetic taluka identifier (`Taluka Alpha`, `Taluka Beta`, `Taluka Gamma`). |
| `reported_at` | ISO-8601 UTC timestamp | Yes | Historical reporting timestamp (`2025-01-10T08:00:00Z` onward). |
| `resolved_at` | ISO-8601 UTC timestamp | Conditional | Populated (`>= reported_at`) when `resolution_status` is `resolved` or `closed`; empty when `pending`. |
| `resolution_status` | Enum (`resolved`, `pending`, `closed`) | Yes | Outcome state showing mix of resolved precedents and recurring unresolved issues. |
| `resolution_summary` | Text | No | Synthetic operational outcome summary; always clearly framed as historical evidence, never a future guarantee. |
| `department_code` | String (`SYNTH_DEPT_*`) | No | Synthetic test-only placeholder department reference; never an official institutional mapping. |
| `source_type` | String (`synthetic_seed_v1`) | Yes | Explicit dataset provenance tag preserved in database storage and retrieval outputs. |
| `is_synthetic` | Boolean (`true` / `false`) | Yes | Always `true` in generated records so synthetic rows remain distinguishable in all layers. |

## Intentional Test Patterns Embedded

1. **Clustered duplicate/recurring water leaks (`HIST-0001`..`HIST-0003`)**: Repeated reports around `Hostel Block B` (`Drinking Water Bay`, `Ground Floor Washroom`), mixing resolved and pending cases.
2. **Cross-locality similar complaints (`HIST-0004` vs `HIST-0005`)**: Garbage accumulation using similar vocabulary in `Central Library Square` vs `East Residential Colony` (`Taluka Alpha` vs `Taluka Beta`).
3. **Vocabulary-overlap decoys (`HIST-0006`)**: Water seeping near electrical switchboard wiring in `South Laboratory Wing` (`synthetic_hostel_maintenance/electrical_fault`) distinct from drinking water plumbing.
4. **Sensitive escalation (`HIST-0007`)**: Confidential `synthetic_campus_safety` record demonstrating privacy-preserving retrieval without PII.

---

## Phase 7 SLA Training Supplement (`datasets/mock_sla_training_supplement.csv`)

While Phase 6's `mock_grievance_history.csv` (`source_type=synthetic_seed_v1`, `800` rows) remains untouched for historical RAG reproducibility, its resolution durations were originally drawn from independent bounded random intervals without modeling backlog queuing latency. To evaluate tabular ML models against baseline estimators on realistic queue dynamics, Phase 7 adds a strictly labeled supplemental benchmark dataset (`RANDOM_SEED = 20260701`, `500` synthetic rows, `HIST-P7-0001` through `HIST-P7-0500`):

```powershell
python scripts/generate_mock_sla_supplement.py
python scripts/train_sla_model.py
```

- **`source_type`:** `synthetic_phase7_sla_v1` (`is_synthetic=true`, zero PII).
- **Experimental Classification:** All models trained on `mock_grievance_history.csv` and/or `mock_sla_training_supplement.csv` are explicitly marked `is_experimental=true` and `dataset_origin=synthetic`.
