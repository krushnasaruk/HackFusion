"""Strict CSV parser and row validator for synthetic historical grievance datasets."""

from __future__ import annotations

import csv
import hashlib
import io
import re
from dataclasses import dataclass
from datetime import UTC, datetime
from uuid import uuid4

from app.core.errors import ValidationAppError
from app.embeddings.models import compute_content_hash
from app.models.historical import HistoricalCaseRecord, ResolutionStatus
from app.models.master_data import normalize_master_code
from app.schemas.master_data import CsvValidationErrorItem

HISTORICAL_REQUIRED_HEADERS: frozenset[str] = frozenset(
    {
        "historical_case_id",
        "category_code",
        "description",
        "summary",
        "jurisdiction",
        "reported_at",
        "resolution_status",
        "source_type",
        "is_synthetic",
    }
)

_TRUE_TOKENS = frozenset({"true", "1", "yes"})
_FALSE_TOKENS = frozenset({"false", "0", "no"})
_VALID_STATUSES = frozenset({s.value for s in ResolutionStatus})
_CASE_ID_PATTERN = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_-]{1,63}$")
_CATEGORY_SLUG_PATTERN = re.compile(r"^[a-z0-9][a-z0-9_-]{1,63}$")
_SENSITIVE_CATEGORY_HINTS = ("safety", "harassment", "ragging", "assault", "icc")


@dataclass(frozen=True, slots=True)
class ParsedHistoricalBatch:
    """Validated historical cases ready for dry-run preview or transactional import."""

    cases: tuple[HistoricalCaseRecord, ...]
    errors: tuple[CsvValidationErrorItem, ...]
    total_rows: int
    checksum_sha256: str
    dominant_source_type: str

    @property
    def is_valid(self) -> bool:
        """Return True only when zero CSV/semantic errors exist."""
        return len(self.errors) == 0


def _parse_bool_flag(
    raw: str | None,
    *,
    row_num: int,
    field: str,
    errors: list[CsvValidationErrorItem],
) -> bool | None:
    cleaned = (raw or "").strip().lower()
    if cleaned in _TRUE_TOKENS:
        return True
    if cleaned in _FALSE_TOKENS:
        return False
    errors.append(
        CsvValidationErrorItem(
            dataset="categories",  # Dataset field literal helper reused below
            row_number=row_num,
            field=field,
            message=f"Invalid boolean '{raw}'. Expected true/false.",
        )
    )
    return None


def _parse_utc_timestamp(
    raw: str | None,
    *,
    row_num: int,
    field: str,
    required: bool,
    errors: list[CsvValidationErrorItem],
) -> datetime | None:
    cleaned = (raw or "").strip()
    if not cleaned:
        if required:
            errors.append(
                CsvValidationErrorItem(
                    dataset="categories",
                    row_number=row_num,
                    field=field,
                    message=f"Required timestamp '{field}' is missing.",
                )
            )
        return None
    normalized = f"{cleaned[:-1]}+00:00" if cleaned.endswith("Z") else cleaned
    try:
        dt = datetime.fromisoformat(normalized)
    except ValueError:
        errors.append(
            CsvValidationErrorItem(
                dataset="categories",
                row_number=row_num,
                field=field,
                message=f"Invalid ISO-8601 timestamp '{cleaned}'.",
            )
        )
        return None
    if dt.tzinfo is None or dt.utcoffset() is None:
        errors.append(
            CsvValidationErrorItem(
                dataset="categories",
                row_number=row_num,
                field=field,
                message=f"Timestamp '{field}' must include explicit timezone or trailing 'Z'.",
            )
        )
        return None
    return dt.astimezone(UTC)


def parse_historical_csv(
    csv_content: str,
    *,
    source_version: str,
    max_file_size: int,
    max_rows: int,
    now: datetime,
    known_categories: frozenset[str] | None = None,
) -> ParsedHistoricalBatch:
    """Validate historical CSV headers, data types, category refs, timestamps, and duplicates."""
    encoded = csv_content.encode("utf-8")
    if len(encoded) > max_file_size:
        raise ValidationAppError(
            f"Historical CSV exceeds maximum size limit of {max_file_size} bytes.",
            code="csv_file_too_large",
        )
    if "\x00" in csv_content:
        raise ValidationAppError(
            "Historical CSV contains invalid null bytes.",
            code="invalid_csv_encoding",
        )

    checksum = hashlib.sha256(encoded).hexdigest()
    cleaned_csv = csv_content.lstrip("\ufeff")
    reader = csv.DictReader(io.StringIO(cleaned_csv, newline=""))
    fieldnames = reader.fieldnames
    errors: list[CsvValidationErrorItem] = []

    def _err(row_num: int, field: str, msg: str) -> None:
        errors.append(
            CsvValidationErrorItem(
                dataset="categories",
                row_number=row_num,
                field=field,
                message=msg,
            )
        )

    if not fieldnames:
        _err(1, "header", "Historical CSV is empty or missing header row.")
        return ParsedHistoricalBatch(
            cases=(),
            errors=tuple(errors),
            total_rows=0,
            checksum_sha256=checksum,
            dominant_source_type="unknown",
        )

    clean_headers = [h.strip() for h in fieldnames if h is not None]
    header_set = set(clean_headers)
    if len(clean_headers) != len(header_set):
        _err(1, "header", "Duplicate header columns are not allowed.")
    missing_headers = sorted(HISTORICAL_REQUIRED_HEADERS - header_set)
    if missing_headers:
        _err(1, "header", f"Missing required CSV columns: {', '.join(missing_headers)}.")
        return ParsedHistoricalBatch(
            cases=(),
            errors=tuple(errors),
            total_rows=0,
            checksum_sha256=checksum,
            dominant_source_type="unknown",
        )

    cases: list[HistoricalCaseRecord] = []
    seen_case_ids: set[str] = set()
    source_types: list[str] = []
    total_rows = 0

    for row_num, raw_row in enumerate(reader, start=2):
        total_rows += 1
        if total_rows > max_rows:
            raise ValidationAppError(
                f"Historical CSV exceeds max row limit of {max_rows}.",
                code="csv_too_many_rows",
            )
        if None in raw_row:
            _err(row_num, "row", "Row has more columns than header definition.")
            continue

        row = {str(k).strip(): (v or "").strip() for k, v in raw_row.items() if k is not None}
        from app.core.security import has_csv_formula_prefix

        formula_field = next(
            (col_name for col_name, col_val in row.items() if has_csv_formula_prefix(col_val)),
            None,
        )
        if formula_field is not None:
            _err(
                row_num,
                formula_field,
                f"Field '{formula_field}' cannot start with spreadsheet formula characters "
                "(=, +, -, @, tab).",
            )
            continue

        case_id = row.get("historical_case_id", "")
        if not case_id or not _CASE_ID_PATTERN.fullmatch(case_id):
            _err(row_num, "historical_case_id", "Missing or invalid historical_case_id.")
            continue
        case_key = case_id.upper()
        if case_key in seen_case_ids:
            _err(row_num, "historical_case_id", f"Duplicate historical_case_id '{case_id}'.")
            continue
        seen_case_ids.add(case_key)

        raw_cat = row.get("category_code", "")
        cat_code = normalize_master_code(raw_cat) if raw_cat else ""
        if not cat_code or not _CATEGORY_SLUG_PATTERN.fullmatch(cat_code):
            _err(row_num, "category_code", f"Invalid category_code '{raw_cat}'.")
            continue
        if known_categories is not None and cat_code not in known_categories:
            _err(
                row_num,
                "category_code",
                f"Unknown or unconfigured category_code '{cat_code}'.",
            )
            continue

        raw_sub = row.get("subcategory_code", "")
        sub_code = normalize_master_code(raw_sub) if raw_sub else None
        if sub_code is not None and not _CATEGORY_SLUG_PATTERN.fullmatch(sub_code):
            _err(row_num, "subcategory_code", f"Invalid subcategory_code '{raw_sub}'.")
            continue

        description = row.get("description", "")
        summary = row.get("summary", "")
        jurisdiction = row.get("jurisdiction", "")
        if not description:
            _err(row_num, "description", "Required field 'description' cannot be empty.")
            continue
        if not summary:
            _err(row_num, "summary", "Required field 'summary' cannot be empty.")
            continue
        if not jurisdiction:
            _err(row_num, "jurisdiction", "Required field 'jurisdiction' cannot be empty.")
            continue

        reported_at = _parse_utc_timestamp(
            row.get("reported_at"),
            row_num=row_num,
            field="reported_at",
            required=True,
            errors=errors,
        )
        resolved_at = _parse_utc_timestamp(
            row.get("resolved_at"),
            row_num=row_num,
            field="resolved_at",
            required=False,
            errors=errors,
        )
        if reported_at is None:
            continue
        if resolved_at is not None and resolved_at < reported_at:
            _err(row_num, "resolved_at", "resolved_at cannot precede reported_at.")
            continue

        raw_status = row.get("resolution_status", "").lower()
        if raw_status not in _VALID_STATUSES:
            _err(
                row_num,
                "resolution_status",
                f"Invalid resolution_status '{raw_status}'. Expected resolved, pending, or closed.",
            )
            continue

        source_type = row.get("source_type", "")
        if not source_type:
            _err(row_num, "source_type", "Required field 'source_type' cannot be empty.")
            continue
        source_types.append(source_type)

        before_err_count = len(errors)
        is_synthetic = _parse_bool_flag(
            row.get("is_synthetic"),
            row_num=row_num,
            field="is_synthetic",
            errors=errors,
        )
        if is_synthetic is None or len(errors) > before_err_count:
            continue

        raw_sens = row.get("is_sensitive", "")
        if raw_sens:
            parsed_sens = _parse_bool_flag(
                raw_sens,
                row_num=row_num,
                field="is_sensitive",
                errors=errors,
            )
            if parsed_sens is None:
                continue
            is_sensitive = parsed_sens
        else:
            combined_hint = f"{cat_code} {sub_code or ''}".lower()
            is_sensitive = any(tok in combined_hint for tok in _SENSITIVE_CATEGORY_HINTS)

        locality = row.get("locality") or None
        landmark = row.get("landmark") or None
        taluka = row.get("taluka") or None
        res_summary = row.get("resolution_summary") or None
        dept_code = row.get("department_code") or None

        cases.append(
            HistoricalCaseRecord(
                id=uuid4(),
                historical_case_id=case_id,
                category_code=cat_code,
                subcategory_code=sub_code,
                description=description,
                summary=summary[:500],
                locality=locality,
                landmark=landmark,
                jurisdiction=jurisdiction,
                taluka=taluka,
                reported_at=reported_at,
                resolved_at=resolved_at,
                resolution_status=ResolutionStatus(raw_status),
                resolution_summary=res_summary,
                department_code=dept_code,
                is_sensitive=is_sensitive,
                source_type=source_type,
                is_synthetic=is_synthetic,
                source_version=source_version,
                raw_record=dict(row),
                content_hash=compute_content_hash(f"{cat_code}|{description}"),
                created_at=now,
                updated_at=now,
            )
        )

    if total_rows == 0:
        _err(2, "rows", "Historical CSV contains zero data rows.")

    dominant_source = source_types[0] if source_types else "synthetic"
    return ParsedHistoricalBatch(
        cases=tuple(cases),
        errors=tuple(errors),
        total_rows=total_rows,
        checksum_sha256=checksum,
        dominant_source_type=dominant_source,
    )
