"""Deterministic generator for the synthetic Phase 6 historical grievance dataset.

Generates datasets/mock_grievance_history.csv with 800 reproducible synthetic records
containing repeated incidents, cross-locality similar issues, vocabulary-overlap decoys,
resolved precedents, and recurring unresolved problems. Contains zero real PII, phone
numbers, emails, student identities, webhooks, or genuine government records.
"""

from __future__ import annotations

import argparse
import csv
import random
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path

RANDOM_SEED = 20260601
DEFAULT_RECORD_COUNT = 800
SOURCE_TYPE = "synthetic_seed_v1"

CSV_HEADERS: tuple[str, ...] = (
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


@dataclass(frozen=True)
class SyntheticTemplate:
    category_code: str
    subcategory_code: str
    department_code: str
    descriptions: tuple[str, ...]
    summaries: tuple[str, ...]
    resolution_summaries: tuple[str, ...]
    recurring_bias: float


@dataclass(frozen=True)
class SyntheticLocation:
    locality: str
    landmarks: tuple[str, ...]
    jurisdiction: str
    taluka: str


TEMPLATES: tuple[SyntheticTemplate, ...] = (
    SyntheticTemplate(
        category_code="synthetic_water_supply",
        subcategory_code="pipeline_leakage",
        department_code="SYNTH_DEPT_WATER",
        descriptions=(
            "Continuous clean water pipeline leakage near {landmark} in {locality} "
            "causing road puddles and low tank pressure for {days} days.",
            "Main water supply valve joint leaking heavily outside {landmark}, {locality}; "
            "steady water wastage observed since {days} days.",
            "Underground drinking water distribution pipe cracked near {landmark} in "
            "{locality}, reducing evening supply pressure.",
        ),
        summaries=(
            "Drinking water pipeline leakage near {landmark} in {locality}.",
            "Main supply valve leak reported around {locality} ({landmark}).",
        ),
        resolution_summaries=(
            "Synthetic resolution: replaced worn valve gasket and pressure-tested "
            "branch line near {locality}.",
            "Synthetic resolution: isolated supply segment, sealed pipeline joint, "
            "and restored pressure.",
        ),
        recurring_bias=0.30,
    ),
    SyntheticTemplate(
        category_code="synthetic_water_supply",
        subcategory_code="drinking_water_cooler",
        department_code="SYNTH_DEPT_WATER",
        descriptions=(
            "Drinking water cooler unit inside {locality} near {landmark} has stopped "
            "cooling and its tap drips nonstop for {days} days.",
            "Filtered drinking water dispenser at {locality} ({landmark}) shows turbid "
            "flow and a broken lever tap.",
        ),
        summaries=(
            "Faulty drinking water cooler at {locality} ({landmark}).",
            "Broken tap and cooling fault on water dispenser in {locality}.",
        ),
        resolution_summaries=(
            "Synthetic resolution: descaled RO cartridges, installed brass tap "
            "assembly, and verified potability.",
            "Synthetic resolution: serviced compressor relay and replaced leaking "
            "spout at {locality}.",
        ),
        recurring_bias=0.25,
    ),
    SyntheticTemplate(
        category_code="synthetic_sanitation",
        subcategory_code="garbage_collection",
        department_code="SYNTH_DEPT_SANITATION",
        descriptions=(
            "Uncollected garbage heap and foul smell accumulating near {landmark} in "
            "{locality} for {days} days without sweeper pickup.",
            "Overflowing municipal waste bins beside {landmark} at {locality} "
            "attracting stray animals and causing strong odor.",
        ),
        summaries=(
            "Uncollected garbage and foul odor at {locality} near {landmark}.",
            "Overflowing solid-waste containers reported at {locality}.",
        ),
        resolution_summaries=(
            "Synthetic resolution: deployed compact waste pickup vehicle, sanitized "
            "bin pad, and updated morning beat.",
            "Synthetic resolution: cleared accumulated refuse near {landmark} and "
            "disinfected surrounding area.",
        ),
        recurring_bias=0.35,
    ),
    SyntheticTemplate(
        category_code="synthetic_sanitation",
        subcategory_code="open_drainage",
        department_code="SYNTH_DEPT_SANITATION",
        descriptions=(
            "Stormwater drain beside {landmark} in {locality} is choked with silt "
            "causing stagnant dirty water logging after mild rain.",
            "Water accumulation from blocked roadside gutter near {landmark}, {locality}; "
            "foul stagnant water blocking footpath.",
        ),
        summaries=(
            "Blocked drainage channel causing water logging at {locality}.",
            "Choked gutter causing stagnant dirty water near {landmark}.",
        ),
        resolution_summaries=(
            "Synthetic resolution: desilted 40m roadside drain channel and cleared outlet grating.",
            "Synthetic resolution: vacuum-jetted blocked culvert near {landmark} in {locality}.",
        ),
        recurring_bias=0.40,
    ),
    SyntheticTemplate(
        category_code="synthetic_hostel_maintenance",
        subcategory_code="electrical_fault",
        department_code="SYNTH_DEPT_HOSTEL",
        descriptions=(
            "Water seeping through roof slab near corridor switchboard wiring at "
            "{locality} ({landmark}), risking electrical short circuit.",
            "Ceiling fan regulator sparking intermittently and corridors dark near "
            "{landmark} inside {locality} for {days} days.",
        ),
        summaries=(
            "Electrical hazard with water seepage near wiring at {locality}.",
            "Sparking switchboard and corridor lighting failure in {locality}.",
        ),
        resolution_summaries=(
            "Synthetic resolution: isolated MCB feed, waterproofed conduit box, and "
            "replaced damaged breaker.",
            "Synthetic resolution: inspected junction wiring and fitted weather-sealed "
            "enclosure at {locality}.",
        ),
        recurring_bias=0.20,
    ),
    SyntheticTemplate(
        category_code="synthetic_roads_infrastructure",
        subcategory_code="road_obstruction",
        department_code="SYNTH_DEPT_ROADS",
        descriptions=(
            "Fallen barricade debris and deep asphalt pothole obstructing single lane "
            "near {landmark} in {locality} for {days} days.",
            "Broken paver blocks and unlit streetlamp pole causing traffic hazard "
            "around {landmark}, {locality}.",
        ),
        summaries=(
            "Road obstruction and surface damage near {landmark} in {locality}.",
            "Traffic hazard from debris and dark streetlight at {locality}.",
        ),
        resolution_summaries=(
            "Synthetic resolution: removed lane obstruction debris and patched "
            "cold-mix asphalt depression.",
            "Synthetic resolution: cleared footpath blockage and restored LED mast "
            "fixture at {locality}.",
        ),
        recurring_bias=0.25,
    ),
    SyntheticTemplate(
        category_code="synthetic_campus_safety",
        subcategory_code="harassment_report",
        department_code="SYNTH_DEPT_SAFETY",
        descriptions=(
            "Anonymous synthetic safety report: repeated verbal intimidation and "
            "unlit blind spot reported near {landmark}, {locality}.",
            "Confidential synthetic complaint: late-evening harassment concern near "
            "access path at {locality} ({landmark}); patrol visibility requested.",
        ),
        summaries=(
            "Confidential safety concern near {landmark} in {locality}.",
            "Harassment and patrol lighting escalation in {locality}.",
        ),
        resolution_summaries=(
            "Synthetic resolution: escalated to review committee, installed "
            "floodlight, and increased evening security rounds.",
            "Synthetic resolution: mandatory human review completed with protective "
            "monitoring along {locality} corridor.",
        ),
        recurring_bias=0.35,
    ),
    SyntheticTemplate(
        category_code="synthetic_academic_admin",
        subcategory_code="certificate_delay",
        department_code="SYNTH_DEPT_ADMIN",
        descriptions=(
            "Synthetic administrative record: bonafide document verification and fee "
            "receipt correction pending at counter near {landmark} in {locality} "
            "for {days} days.",
            "Synthetic library/lab portal record: scholarship attestation queue "
            "delayed over {days} days at {locality}.",
        ),
        summaries=(
            "Pending administrative record processing at {locality}.",
            "Delayed certificate verification queue in {locality}.",
        ),
        resolution_summaries=(
            "Synthetic resolution: processed document queue and issued signed digital "
            "verification slip.",
            "Synthetic resolution: reconciled ledger entry and closed administrative backlog.",
        ),
        recurring_bias=0.20,
    ),
)

LOCATIONS: tuple[SyntheticLocation, ...] = (
    SyntheticLocation(
        locality="Hostel Block B",
        landmarks=(
            "Ground Floor Washroom",
            "North Wing Stairwell",
            "Drinking Water Bay",
        ),
        jurisdiction="Synthetic Campus Zone",
        taluka="Taluka Alpha",
    ),
    SyntheticLocation(
        locality="Central Library Square",
        landmarks=("Reading Hall Gate", "Main Portico", "Cycle Stand Area"),
        jurisdiction="Synthetic Campus Zone",
        taluka="Taluka Alpha",
    ),
    SyntheticLocation(
        locality="North Campus Sector A",
        landmarks=("Overhead Tank Crossing", "Lecture Complex Walkway", "Gate No 2"),
        jurisdiction="Synthetic District North",
        taluka="Taluka Alpha",
    ),
    SyntheticLocation(
        locality="East Residential Colony",
        landmarks=("Community Park Corner", "Sector 4 Chowk", "Substation Lane"),
        jurisdiction="Synthetic District North",
        taluka="Taluka Beta",
    ),
    SyntheticLocation(
        locality="West Market Road",
        landmarks=("Bus Shelter Depot", "Clock Tower Circle", "Drainage Culvert 3"),
        jurisdiction="Synthetic District South",
        taluka="Taluka Beta",
    ),
    SyntheticLocation(
        locality="South Laboratory Wing",
        landmarks=("Chemistry Annex", "Workshop Yard", "Emergency Exit Ramp"),
        jurisdiction="Synthetic District South",
        taluka="Taluka Gamma",
    ),
)


def build_synthetic_records(
    count: int = DEFAULT_RECORD_COUNT, seed: int = RANDOM_SEED
) -> list[dict[str, str]]:
    """Deterministically generate synthetic historical records without PII."""
    rng = random.Random(seed)  # noqa: S311 - intentional seeded synthetic generator
    base_start = datetime(2025, 1, 10, 8, 0, tzinfo=UTC)
    rows: list[dict[str, str]] = []

    # First inject targeted evaluation scenario clusters (first 40 rows) so known duplicates,
    # cross-locality similar complaints, vocabulary decoys, unresolved clusters, and resolved
    # precedents exist predictably at stable indices.
    clustered_specs: list[tuple[SyntheticTemplate, SyntheticLocation, str, int, str]] = [
        (
            TEMPLATES[0],
            LOCATIONS[0],
            "Water supply valve joint leaking outside Drinking Water Bay",
            180,
            "resolved",
        ),
        (
            TEMPLATES[0],
            LOCATIONS[0],
            "Drinking Water Bay pipe burst in Hostel Block B",
            181,
            "pending",
        ),
        (
            TEMPLATES[1],
            LOCATIONS[0],
            "Drinking water cooler broken at Ground Floor Washroom",
            220,
            "resolved",
        ),
        (
            TEMPLATES[2],
            LOCATIONS[1],
            "Garbage heap near Main Portico at Central Library Square",
            300,
            "resolved",
        ),
        (
            TEMPLATES[2],
            LOCATIONS[3],
            "Garbage heap near Community Park Corner in East Residential Colony",
            301,
            "resolved",
        ),
        (
            TEMPLATES[4],
            LOCATIONS[5],
            "Water seeping onto corridor electrical switchboard in Chemistry Annex",
            350,
            "resolved",
        ),
        (
            TEMPLATES[6],
            LOCATIONS[0],
            "Confidential lighting and safety escalation near North Wing Stairwell",
            410,
            "closed",
        ),
    ]
    for offset, (tmpl, loc, custom_note, day_off, status) in enumerate(clustered_specs, start=1):
        reported = base_start + timedelta(days=day_off, hours=offset)
        resolved = ""
        res_summary = ""
        if status != "pending":
            resolved = (
                (reported + timedelta(days=2 + (offset % 3))).isoformat().replace("+00:00", "Z")
            )
            res_summary = tmpl.resolution_summaries[0].format(
                locality=loc.locality, landmark=loc.landmarks[0]
            )
        else:
            res_summary = (
                "Synthetic note: recurring issue currently awaiting field maintenance closure."
            )
        rows.append(
            {
                "historical_case_id": f"HIST-{offset:04d}",
                "category_code": tmpl.category_code,
                "subcategory_code": tmpl.subcategory_code,
                "description": (
                    f"[Synthetic Cluster Case] {custom_note} ({loc.locality}, {loc.landmarks[0]})."
                ),
                "summary": custom_note,
                "locality": loc.locality,
                "landmark": loc.landmarks[0],
                "jurisdiction": loc.jurisdiction,
                "taluka": loc.taluka,
                "reported_at": reported.isoformat().replace("+00:00", "Z"),
                "resolved_at": resolved,
                "resolution_status": status,
                "resolution_summary": res_summary,
                "department_code": tmpl.department_code,
                "source_type": SOURCE_TYPE,
                "is_synthetic": "true",
            }
        )

    for idx in range(len(rows) + 1, count + 1):
        tmpl = rng.choice(TEMPLATES)
        loc = rng.choice(LOCATIONS)
        landmark = rng.choice(loc.landmarks)
        days_issue = rng.randint(1, 14)
        day_offset = rng.randint(0, 650)
        hour_offset = rng.randint(0, 23)
        reported = base_start + timedelta(days=day_offset, hours=hour_offset)

        roll = rng.random()
        if roll < tmpl.recurring_bias:
            status = "pending"
            resolved = ""
            res_summary = (
                f"Synthetic unresolved note: recurring {tmpl.subcategory_code} "
                f"backlog in {loc.locality}."
            )
        elif roll < 0.85:
            status = "resolved"
            resolved = (
                (reported + timedelta(days=rng.randint(1, 12), hours=rng.randint(1, 12)))
                .isoformat()
                .replace("+00:00", "Z")
            )
            res_summary = rng.choice(tmpl.resolution_summaries).format(
                locality=loc.locality,
                landmark=landmark,
            )
        else:
            status = "closed"
            resolved = (
                (reported + timedelta(days=rng.randint(2, 15))).isoformat().replace("+00:00", "Z")
            )
            res_summary = rng.choice(tmpl.resolution_summaries).format(
                locality=loc.locality,
                landmark=landmark,
            )

        desc = rng.choice(tmpl.descriptions).format(
            locality=loc.locality,
            landmark=landmark,
            days=days_issue,
        )
        summary = rng.choice(tmpl.summaries).format(
            locality=loc.locality,
            landmark=landmark,
        )

        rows.append(
            {
                "historical_case_id": f"HIST-{idx:04d}",
                "category_code": tmpl.category_code,
                "subcategory_code": tmpl.subcategory_code,
                "description": desc,
                "summary": summary,
                "locality": loc.locality,
                "landmark": landmark,
                "jurisdiction": loc.jurisdiction,
                "taluka": loc.taluka,
                "reported_at": reported.isoformat().replace("+00:00", "Z"),
                "resolved_at": resolved,
                "resolution_status": status,
                "resolution_summary": res_summary,
                "department_code": tmpl.department_code,
                "source_type": SOURCE_TYPE,
                "is_synthetic": "true",
            }
        )
    return rows


def main() -> None:
    repo_root = Path(__file__).resolve().parents[1]
    parser = argparse.ArgumentParser(description="Generate synthetic historical grievance dataset.")
    parser.add_argument(
        "--output",
        type=Path,
        default=repo_root / "datasets" / "mock_grievance_history.csv",
        help="Destination CSV path.",
    )
    parser.add_argument("--count", type=int, default=DEFAULT_RECORD_COUNT)
    parser.add_argument("--seed", type=int, default=RANDOM_SEED)
    args = parser.parse_args()

    rows = build_synthetic_records(count=args.count, seed=args.seed)
    args.output.parent.mkdir(parents=True, exist_ok=True)
    with args.output.open("w", encoding="utf-8", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=list(CSV_HEADERS))
        writer.writeheader()
        writer.writerows(rows)
    print(f"Generated {len(rows)} synthetic historical records at {args.output} (seed={args.seed})")


if __name__ == "__main__":
    main()
