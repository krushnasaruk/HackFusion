"""Convert the organisers' official district CSV files into the existing importer formats."""

from __future__ import annotations

import csv
import io
import json
from collections.abc import Iterable, Sequence

OFFICIAL_JURISDICTION = "Nanded District"

_RESOLUTION_STATUS = {
    "submitted": "pending",
    "in progress": "pending",
    "resolved": "resolved",
    "closed": "closed",
}


def _rows(content: str, required: Iterable[str]) -> list[dict[str, str]]:
    reader = csv.DictReader(io.StringIO(content.removeprefix("\ufeff")))
    missing = sorted(set(required) - set(reader.fieldnames or ()))
    if missing:
        raise ValueError(f"Official CSV is missing columns: {', '.join(missing)}")
    return [{key: (value or "").strip() for key, value in row.items()} for row in reader]


def _to_csv(rows: Sequence[dict[str, str]]) -> str:
    if not rows:
        raise ValueError("Official CSV has no data rows.")
    buffer = io.StringIO()
    writer = csv.DictWriter(buffer, fieldnames=list(rows[0]))
    writer.writeheader()
    writer.writerows(rows)
    return buffer.getvalue()


def _flag(value: str) -> bool:
    lowered = value.lower()
    if lowered not in {"true", "false"}:
        raise ValueError(f"Expected True or False in the official CSV, got '{value}'.")
    return lowered == "true"


def _timestamp(day: str) -> str:
    """Dates in the sheets have no time, so they are read as midnight Indian time."""
    return f"{day}T00:00:00+05:30" if day else ""


def convert_departments(content: str) -> str:
    """Convert the department directory into the master-data importer format."""
    required = (
        "department_id",
        "department_name",
        "service_scope",
        "jurisdiction_type",
        "jurisdiction_mapping",
        "contact_email_demo",
        "contact_channel",
        "mock_webhook_id",
        "notes",
    )
    return _to_csv(
        [
            {
                "department_code": row["department_id"].lower(),
                "department_name": row["department_name"],
                "description": row["service_scope"],
                "jurisdiction": OFFICIAL_JURISDICTION,
                "taluka": "",
                "is_active": "true",
                "contact_channel_metadata": json.dumps(
                    {
                        "email": row["contact_email_demo"],
                        "channel": row["contact_channel"],
                        "jurisdiction_type": row["jurisdiction_type"],
                        "jurisdiction_mapping": row["jurisdiction_mapping"],
                        "notes": row["notes"],
                    }
                ),
                "mock_webhook_endpoint": f"mock://webhook/{row['mock_webhook_id']}",
            }
            for row in _rows(content, required)
        ]
    )


def convert_categories(content: str) -> str:
    """Convert the category master, keeping one category code per policy row.

    Each sheet row has its own sensitivity, SLA and department. A flat code per row means a
    citizen's choice always resolves to exactly one policy.
    """
    required = (
        "category_id",
        "category",
        "subcategory",
        "responsible_department_id",
        "default_assignee",
        "sla_days",
        "sensitive",
        "identity_hiding",
        "default_priority",
        "auto_resolution_allowed",
        "policy_note",
    )
    converted: list[dict[str, str]] = []
    for row in _rows(content, required):
        sensitive = _flag(row["sensitive"])
        auto_resolution = _flag(row["auto_resolution_allowed"])
        converted.append(
            {
                "category_code": row["category_id"].lower(),
                "category_name": f"{row['category']}: {row['subcategory']}",
                "subcategory_code": "",
                "subcategory_name": "",
                "description": (
                    f"Default priority {row['default_priority']}. {row['policy_note']}"
                ),
                "department_code": row["responsible_department_id"].lower(),
                "default_assignee": row["default_assignee"],
                "is_sensitive": str(sensitive).lower(),
                "requires_identity_hiding": str(_flag(row["identity_hiding"])).lower(),
                "requires_human_review": str(sensitive or not auto_resolution).lower(),
                "auto_resolution_allowed": str(auto_resolution).lower(),
                "default_sla_days": row["sla_days"],
                "is_active": "true",
            }
        )
    return _to_csv(converted)


def convert_history(content: str) -> str:
    """Convert the grievance history into the historical-case importer format."""
    required = (
        "grievance_id",
        "complaint_text",
        "category_id",
        "department_id",
        "broad_location_taluka",
        "broad_location_locality",
        "submission_date",
        "resolution_date",
        "status",
        "resolution_text",
        "citizen_feedback",
        "priority",
        "sla_days",
        "sensitive",
        "identity_hiding",
        "resolution_actor",
        "ai_auto_closed",
        "data_origin",
    )
    converted: list[dict[str, str]] = []
    for row in _rows(content, required):
        status = _RESOLUTION_STATUS.get(row["status"].lower())
        if status is None:
            raise ValueError(f"Unknown status '{row['status']}' in {row['grievance_id']}.")
        converted.append(
            {
                "historical_case_id": row["grievance_id"],
                "category_code": row["category_id"].lower(),
                "description": row["complaint_text"],
                "summary": row["complaint_text"],
                "locality": row["broad_location_locality"],
                "jurisdiction": OFFICIAL_JURISDICTION,
                "taluka": row["broad_location_taluka"],
                "reported_at": _timestamp(row["submission_date"]),
                "resolved_at": _timestamp(row["resolution_date"]),
                "resolution_status": status,
                "resolution_summary": row["resolution_text"],
                "department_code": row["department_id"].lower(),
                "source_type": row["data_origin"].lower(),
                "is_synthetic": str(row["data_origin"].upper().startswith("SYNTHETIC")).lower(),
                "is_sensitive": str(_flag(row["sensitive"])).lower(),
                "identity_hiding": row["identity_hiding"],
                "original_status": row["status"],
                "citizen_feedback": row["citizen_feedback"],
                "priority": row["priority"],
                "sla_days": row["sla_days"],
                "resolution_actor": row["resolution_actor"],
                "ai_auto_closed": row["ai_auto_closed"],
            }
        )
    return _to_csv(converted)
