"""Seeded synthetic Phase 7 SLA training supplement generator (zero PII).

Generates explicitly marked synthetic records (`source_type=synthetic_phase7_sla_v1`,
`is_synthetic=true`) that model realistic operational queue physics (department backlog,
locality recurrence bursts, and category/urgency latency patterns) alongside Phase 6's
`mock_grievance_history.csv`.
"""

from __future__ import annotations

import argparse
import csv
import random
from datetime import UTC, datetime, timedelta
from pathlib import Path

DEFAULT_COUNT = 500
RANDOM_SEED = 20260701
SOURCE_TYPE = "synthetic_phase7_sla_v1"

FIELDNAMES = (
    "historical_case_id",
    "category_code",
    "subcategory_code",
    "description",
    "summary",
    "locality",
    "landmark",
    "jurisdiction",
    "taluka",
    "reported_at",
    "resolved_at",
    "resolution_status",
    "resolution_summary",
    "department_code",
    "source_type",
    "is_synthetic",
)

_CATEGORIES: tuple[tuple[str, str, str, float], ...] = (
    ("synthetic_water_supply", "pipeline_leakage", "SYNTH_DEPT_WATER", 5.0),
    ("synthetic_water_supply", "drinking_water_cooler", "SYNTH_DEPT_WATER", 5.0),
    ("synthetic_sanitation", "garbage_collection", "SYNTH_DEPT_SANITATION", 6.0),
    ("synthetic_sanitation", "open_drainage", "SYNTH_DEPT_SANITATION", 6.0),
    ("synthetic_hostel_maintenance", "electrical_fault", "SYNTH_DEPT_HOSTEL", 5.0),
    ("synthetic_roads_infrastructure", "road_obstruction", "SYNTH_DEPT_ROADS", 7.0),
    ("synthetic_campus_safety", "harassment_report", "SYNTH_DEPT_SAFETY", 3.0),
    ("synthetic_academic_admin", "certificate_delay", "SYNTH_DEPT_ADMIN", 6.0),
)

_LOCALITIES: tuple[tuple[str, str, str, str, float], ...] = (
    ("Hostel Block B", "Drinking Water Bay", "Synthetic Campus Zone", "Taluka Alpha", 1.35),
    ("Central Library Square", "Reading Hall Gate", "Synthetic Campus Zone", "Taluka Alpha", 1.0),
    (
        "North Campus Sector A",
        "Lecture Complex Walkway",
        "Synthetic District North",
        "Taluka Alpha",
        1.2,
    ),
    ("East Residential Colony", "Sector 4 Chowk", "Synthetic District North", "Taluka Beta", 1.45),
    ("West Market Road", "Bus Shelter Depot", "Synthetic District South", "Taluka Beta", 1.1),
    ("South Laboratory Wing", "Chemistry Annex", "Synthetic District South", "Taluka Gamma", 0.9),
)


def build_sla_supplement_records(
    count: int = DEFAULT_COUNT,
    seed: int = RANDOM_SEED,
) -> list[dict[str, str]]:
    """Deterministically build synthetic backlog-correlated SLA historical records (no PII)."""
    rng = random.Random(seed)  # noqa: S311 - intentional reproducible synthetic benchmark
    base_start = datetime(2025, 1, 15, 8, 0, tzinfo=UTC)
    rows: list[dict[str, str]] = []
    dept_open_until: dict[str, list[datetime]] = {}

    # Sample timestamps chronologically with mild seasonal backlog waves.
    report_times = sorted(
        base_start + timedelta(days=rng.randint(0, 635), hours=rng.randint(0, 23))
        for _ in range(count)
    )

    for idx, reported in enumerate(report_times, start=1):
        cat, sub, dept, base_sla = rng.choice(_CATEGORIES)
        loc, landmark, juris, taluka, loc_delay_factor = rng.choice(_LOCALITIES)

        active_queue = [dt for dt in dept_open_until.get(dept, []) if dt > reported]
        backlog_count = len(active_queue)

        urgent_wave = rng.random() < 0.28
        seasonal_peak = reported.month in {6, 7, 8, 12}

        # Causal backlog + locality + seasonal effect determining resolution duration & breach.
        expected_days = (
            1.6
            + 0.42 * min(backlog_count, 25)
            + (1.4 if loc_delay_factor > 1.25 else 0.0)
            + (1.2 if seasonal_peak else 0.0)
            + (0.5 if sub in {"pipeline_leakage", "open_drainage", "road_obstruction"} else 0.0)
            + (0.8 if not urgent_wave else -0.4)
        )
        noise = rng.uniform(-0.9, 1.3)
        duration_days = round(max(0.8, expected_days * loc_delay_factor * 0.8 + noise), 2)

        # Leave ~15% pending to induce realistic rolling department backlog.
        if rng.random() < 0.15:
            status = "pending"
            resolved_dt_str = ""
            # Assume pending stays in queue ~12 days so nearby future arrivals observe backlog.
            active_queue.append(reported + timedelta(days=12))
            res_summary = f"Synthetic unresolved SLA backlog item in {loc} under {dept}."
        else:
            status = "resolved" if rng.random() < 0.8 else "closed"
            resolved_dt = reported + timedelta(days=duration_days)
            resolved_dt_str = resolved_dt.isoformat().replace("+00:00", "Z")
            active_queue.append(resolved_dt)
            breached_tag = "after SLA threshold" if duration_days > base_sla else "within SLA"
            res_summary = (
                f"Synthetic resolution completed ({breached_tag}, {duration_days:.1f}d) "
                f"for {sub} at {loc}."
            )

        dept_open_until[dept] = active_queue
        cue = (
            "safety escalation burst"
            if (cat == "synthetic_campus_safety" or urgent_wave)
            else "delay backlog"
        )
        desc = (
            f"Synthetic Phase 7 SLA record: recurring {sub.replace('_', ' ')} ({cue}) "
            f"reported near {landmark}, {loc} affecting queue workload ({backlog_count} active)."
        )
        rows.append(
            {
                "historical_case_id": f"HIST-P7-{idx:04d}",
                "category_code": cat,
                "subcategory_code": sub,
                "description": desc,
                "summary": f"Synthetic {sub.replace('_', ' ')} workload sample at {loc}.",
                "locality": loc,
                "landmark": landmark,
                "jurisdiction": juris,
                "taluka": taluka,
                "reported_at": reported.isoformat().replace("+00:00", "Z"),
                "resolved_at": resolved_dt_str,
                "resolution_status": status,
                "resolution_summary": res_summary,
                "department_code": dept,
                "source_type": SOURCE_TYPE,
                "is_synthetic": "true",
            }
        )
    return rows


def main() -> None:
    repo_root = Path(__file__).resolve().parents[1]
    parser = argparse.ArgumentParser(description="Generate Phase 7 synthetic SLA supplement CSV.")
    parser.add_argument(
        "--output",
        type=Path,
        default=repo_root / "datasets" / "mock_sla_training_supplement.csv",
    )
    parser.add_argument("--count", type=int, default=DEFAULT_COUNT)
    parser.add_argument("--seed", type=int, default=RANDOM_SEED)
    args = parser.parse_args()

    rows = build_sla_supplement_records(count=args.count, seed=args.seed)
    args.output.parent.mkdir(parents=True, exist_ok=True)
    with args.output.open("w", encoding="utf-8", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=FIELDNAMES)
        writer.writeheader()
        writer.writerows(rows)
    print(f"Generated {len(rows)} Phase 7 synthetic SLA rows at {args.output}")


if __name__ == "__main__":
    main()
