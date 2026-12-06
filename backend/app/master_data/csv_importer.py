"""Strict CSV parser and row-level validator for HackFusion master data."""

from __future__ import annotations

import csv
import io
import json
from dataclasses import dataclass
from datetime import datetime
from typing import Any, Literal
from uuid import UUID, uuid4

from app.core.errors import ValidationAppError
from app.models.master_data import (
    CategoryDepartmentMappingRecord,
    DepartmentRecord,
    GrievanceCategoryRecord,
    normalize_master_code,
)
from app.schemas.master_data import CsvValidationErrorItem

DatasetName = Literal["departments", "categories", "mappings"]

DEPARTMENT_REQUIRED_HEADERS: frozenset[str] = frozenset(
    {"department_code", "department_name", "jurisdiction", "is_active"}
)
CATEGORY_REQUIRED_HEADERS: frozenset[str] = frozenset(
    {
        "category_code",
        "category_name",
        "subcategory_code",
        "subcategory_name",
        "department_code",
        "is_sensitive",
        "requires_identity_hiding",
        "requires_human_review",
        "auto_resolution_allowed",
        "default_sla_days",
        "is_active",
    }
)
MAPPING_REQUIRED_HEADERS: frozenset[str] = frozenset(
    {"category_code", "department_code", "priority", "is_primary", "is_active"}
)

_TRUE_TOKENS = frozenset({"true", "1", "yes"})
_FALSE_TOKENS = frozenset({"false", "0", "no"})


@dataclass(frozen=True, slots=True)
class ParsedMasterDataBatch:
    """Validated batch ready for dry-run inspection or atomic repository persistence."""

    departments: tuple[DepartmentRecord, ...]
    categories: tuple[GrievanceCategoryRecord, ...]
    mappings: tuple[CategoryDepartmentMappingRecord, ...]
    errors: tuple[CsvValidationErrorItem, ...]
    departments_parsed: int
    categories_parsed: int
    mappings_parsed: int

    @property
    def is_valid(self) -> bool:
        """Return True when zero validation errors occurred."""
        return len(self.errors) == 0


def _read_csv_rows(
    raw_csv: str,
    *,
    dataset: DatasetName,
    required_headers: frozenset[str],
    max_file_size: int,
    max_rows: int,
    errors: list[CsvValidationErrorItem],
) -> tuple[list[tuple[int, dict[str, str]]], bool]:
    encoded_len = len(raw_csv.encode("utf-8"))
    if encoded_len > max_file_size:
        raise ValidationAppError(
            f"{dataset} CSV exceeds maximum allowed size of {max_file_size} bytes.",
            code="csv_file_too_large",
        )
    if "\x00" in raw_csv:
        raise ValidationAppError(
            f"{dataset} CSV contains invalid null bytes.",
            code="invalid_csv_encoding",
        )

    cleaned_text = raw_csv.lstrip("\ufeff")
    reader = csv.DictReader(io.StringIO(cleaned_text, newline=""))
    fieldnames = reader.fieldnames
    if not fieldnames:
        errors.append(
            CsvValidationErrorItem(
                dataset=dataset,
                row_number=1,
                field="header",
                message="CSV file is empty or missing header row.",
            )
        )
        return [], False

    normalized_headers = [h.strip() for h in fieldnames]
    if any(not h for h in normalized_headers):
        errors.append(
            CsvValidationErrorItem(
                dataset=dataset,
                row_number=1,
                field="header",
                message="CSV header contains blank column names.",
            )
        )
        return [], False
    if len(set(normalized_headers)) != len(normalized_headers):
        errors.append(
            CsvValidationErrorItem(
                dataset=dataset,
                row_number=1,
                field="header",
                message="CSV header contains duplicate column names.",
            )
        )
        return [], False

    missing = sorted(required_headers - set(normalized_headers))
    if missing:
        errors.append(
            CsvValidationErrorItem(
                dataset=dataset,
                row_number=1,
                field="header",
                message=f"Missing required CSV header columns: {', '.join(missing)}.",
            )
        )
        return [], False

    rows: list[tuple[int, dict[str, str]]] = []
    for idx, raw_row in enumerate(reader, start=2):
        if len(rows) >= max_rows:
            raise ValidationAppError(
                f"{dataset} CSV exceeds maximum row limit of {max_rows}.",
                code="csv_row_limit_exceeded",
            )
        if None in raw_row:
            errors.append(
                CsvValidationErrorItem(
                    dataset=dataset,
                    row_number=idx,
                    field="row",
                    message="Row has more columns than header.",
                )
            )
            continue
        if any(val is None for val in raw_row.values()):
            errors.append(
                CsvValidationErrorItem(
                    dataset=dataset,
                    row_number=idx,
                    field="row",
                    message="Row has fewer columns than header.",
                )
            )
            continue
        cleaned_row = {k.strip(): str(v).strip() for k, v in raw_row.items() if k is not None}
        from app.core.security import has_csv_formula_prefix

        formula_field: str | None = None
        for col_name, col_val in cleaned_row.items():
            if has_csv_formula_prefix(col_val):
                formula_field = col_name
                break
        if formula_field is not None:
            errors.append(
                CsvValidationErrorItem(
                    dataset=dataset,
                    row_number=idx,
                    field=formula_field,
                    message=(
                        f"Field '{formula_field}' cannot start with spreadsheet formula "
                        "characters (=, +, -, @, tab)."
                    ),
                )
            )
            continue
        rows.append((idx, cleaned_row))
    return rows, True


def _parse_bool(
    raw: str,
    *,
    dataset: DatasetName,
    row_number: int,
    field: str,
    errors: list[CsvValidationErrorItem],
) -> bool | None:
    token = raw.strip().lower()
    if token in _TRUE_TOKENS:
        return True
    if token in _FALSE_TOKENS:
        return False
    errors.append(
        CsvValidationErrorItem(
            dataset=dataset,
            row_number=row_number,
            field=field,
            message=f"Invalid boolean value '{raw}'. Expected true/false.",
        )
    )
    return None


def _parse_int_range(
    raw: str,
    *,
    min_value: int,
    max_value: int,
    dataset: DatasetName,
    row_number: int,
    field: str,
    errors: list[CsvValidationErrorItem],
) -> int | None:
    try:
        parsed = int(raw.strip())
    except ValueError:
        errors.append(
            CsvValidationErrorItem(
                dataset=dataset,
                row_number=row_number,
                field=field,
                message=f"Invalid integer value '{raw}'.",
            )
        )
        return None
    if not (min_value <= parsed <= max_value):
        errors.append(
            CsvValidationErrorItem(
                dataset=dataset,
                row_number=row_number,
                field=field,
                message=f"Value {parsed} must be between {min_value} and {max_value}.",
            )
        )
        return None
    return parsed


def _parse_departments_csv(
    raw_csv: str,
    *,
    source_version: str,
    now: datetime,
    max_file_size: int,
    max_rows: int,
    errors: list[CsvValidationErrorItem],
) -> tuple[list[DepartmentRecord], int]:
    rows, header_ok = _read_csv_rows(
        raw_csv,
        dataset="departments",
        required_headers=DEPARTMENT_REQUIRED_HEADERS,
        max_file_size=max_file_size,
        max_rows=max_rows,
        errors=errors,
    )
    if not header_ok:
        return [], 0

    parsed_depts: list[DepartmentRecord] = []
    seen_codes: set[str] = set()
    for row_num, row in rows:
        try:
            code = normalize_master_code(row["department_code"], field_name="department_code")
        except ValueError as exc:
            errors.append(
                CsvValidationErrorItem(
                    dataset="departments",
                    row_number=row_num,
                    field="department_code",
                    message=str(exc),
                )
            )
            continue

        if code in seen_codes:
            errors.append(
                CsvValidationErrorItem(
                    dataset="departments",
                    row_number=row_num,
                    field="department_code",
                    message=f"Duplicate department_code '{code}' in CSV.",
                )
            )
            continue
        seen_codes.add(code)

        is_active = _parse_bool(
            row["is_active"],
            dataset="departments",
            row_number=row_num,
            field="is_active",
            errors=errors,
        )
        raw_contact = row.get("contact_channel_metadata", "")
        contact_meta: dict[str, Any] = {}
        if raw_contact:
            try:
                loaded = json.loads(raw_contact)
            except json.JSONDecodeError:
                errors.append(
                    CsvValidationErrorItem(
                        dataset="departments",
                        row_number=row_num,
                        field="contact_channel_metadata",
                        message="contact_channel_metadata must be valid JSON object.",
                    )
                )
                continue
            if not isinstance(loaded, dict):
                errors.append(
                    CsvValidationErrorItem(
                        dataset="departments",
                        row_number=row_num,
                        field="contact_channel_metadata",
                        message="contact_channel_metadata must be a JSON object.",
                    )
                )
                continue
            contact_meta = loaded

        if is_active is None:
            continue

        try:
            dept = DepartmentRecord(
                id=uuid4(),
                department_code=code,
                department_name=row["department_name"],
                description=row.get("description", ""),
                jurisdiction=row["jurisdiction"],
                taluka=row.get("taluka") or None,
                is_active=is_active,
                contact_channel_metadata=contact_meta,
                mock_webhook_endpoint=row.get("mock_webhook_endpoint") or None,
                source_version=source_version,
                created_at=now,
                updated_at=now,
            )
        except ValueError as exc:
            errors.append(
                CsvValidationErrorItem(
                    dataset="departments",
                    row_number=row_num,
                    field="row",
                    message=str(exc),
                )
            )
            continue
        parsed_depts.append(dept)
    return parsed_depts, len(rows)


def _parse_categories_and_inline_mappings(
    raw_csv: str,
    *,
    source_version: str,
    now: datetime,
    max_file_size: int,
    max_rows: int,
    known_departments: dict[str, UUID],
    errors: list[CsvValidationErrorItem],
) -> tuple[list[GrievanceCategoryRecord], list[CategoryDepartmentMappingRecord], int]:
    rows, header_ok = _read_csv_rows(
        raw_csv,
        dataset="categories",
        required_headers=CATEGORY_REQUIRED_HEADERS,
        max_file_size=max_file_size,
        max_rows=max_rows,
        errors=errors,
    )
    if not header_ok:
        return [], [], 0

    parsed_cats: list[GrievanceCategoryRecord] = []
    parsed_maps: list[CategoryDepartmentMappingRecord] = []
    seen_keys: set[tuple[str, str]] = set()
    category_names_by_code: dict[str, str] = {}

    for row_num, row in rows:
        try:
            cat_code = normalize_master_code(row["category_code"], field_name="category_code")
        except ValueError as exc:
            errors.append(
                CsvValidationErrorItem(
                    dataset="categories",
                    row_number=row_num,
                    field="category_code",
                    message=str(exc),
                )
            )
            continue

        raw_sub_code = row["subcategory_code"]
        sub_code: str | None = None
        if raw_sub_code:
            try:
                sub_code = normalize_master_code(raw_sub_code, field_name="subcategory_code")
            except ValueError as exc:
                errors.append(
                    CsvValidationErrorItem(
                        dataset="categories",
                        row_number=row_num,
                        field="subcategory_code",
                        message=str(exc),
                    )
                )
                continue

        cat_key = (cat_code, sub_code or "")
        if cat_key in seen_keys:
            errors.append(
                CsvValidationErrorItem(
                    dataset="categories",
                    row_number=row_num,
                    field="category_code",
                    message=(
                        f"Duplicate category entry ({cat_code}, {sub_code or '<none>'}) in CSV."
                    ),
                )
            )
            continue
        seen_keys.add(cat_key)

        cat_name = row["category_name"].strip()
        if not cat_name:
            errors.append(
                CsvValidationErrorItem(
                    dataset="categories",
                    row_number=row_num,
                    field="category_name",
                    message="category_name cannot be blank.",
                )
            )
            continue
        prev_name = category_names_by_code.get(cat_code)
        if prev_name is not None and prev_name != cat_name:
            errors.append(
                CsvValidationErrorItem(
                    dataset="categories",
                    row_number=row_num,
                    field="category_name",
                    message=(
                        f"Inconsistent category_name '{cat_name}' for category_code '{cat_code}' "
                        f"(expected '{prev_name}')."
                    ),
                )
            )
            continue
        category_names_by_code[cat_code] = cat_name

        is_sensitive = _parse_bool(
            row["is_sensitive"],
            dataset="categories",
            row_number=row_num,
            field="is_sensitive",
            errors=errors,
        )
        req_id_hide = _parse_bool(
            row["requires_identity_hiding"],
            dataset="categories",
            row_number=row_num,
            field="requires_identity_hiding",
            errors=errors,
        )
        req_hr = _parse_bool(
            row["requires_human_review"],
            dataset="categories",
            row_number=row_num,
            field="requires_human_review",
            errors=errors,
        )
        auto_res = _parse_bool(
            row["auto_resolution_allowed"],
            dataset="categories",
            row_number=row_num,
            field="auto_resolution_allowed",
            errors=errors,
        )
        is_active = _parse_bool(
            row["is_active"],
            dataset="categories",
            row_number=row_num,
            field="is_active",
            errors=errors,
        )
        sla_days = _parse_int_range(
            row["default_sla_days"],
            min_value=1,
            max_value=365,
            dataset="categories",
            row_number=row_num,
            field="default_sla_days",
            errors=errors,
        )
        if (
            is_sensitive is None
            or req_id_hide is None
            or req_hr is None
            or auto_res is None
            or is_active is None
            or sla_days is None
        ):
            continue

        try:
            cat_record = GrievanceCategoryRecord(
                id=uuid4(),
                category_code=cat_code,
                category_name=cat_name,
                subcategory_code=sub_code,
                subcategory_name=row["subcategory_name"] or None,
                description=row.get("description", ""),
                is_sensitive=is_sensitive,
                requires_identity_hiding=req_id_hide,
                requires_human_review=req_hr,
                auto_resolution_allowed=auto_res,
                default_sla_days=sla_days,
                is_active=is_active,
                source_version=source_version,
                created_at=now,
                updated_at=now,
            )
        except ValueError as exc:
            errors.append(
                CsvValidationErrorItem(
                    dataset="categories",
                    row_number=row_num,
                    field="policy_flags",
                    message=str(exc),
                )
            )
            continue

        # Validate department reference and build deterministic inline mappings.
        raw_primary_dept = row["department_code"]
        if not raw_primary_dept:
            errors.append(
                CsvValidationErrorItem(
                    dataset="categories",
                    row_number=row_num,
                    field="department_code",
                    message="department_code cannot be empty.",
                )
            )
            continue
        try:
            primary_dept_code = normalize_master_code(
                raw_primary_dept,
                field_name="department_code",
            )
        except ValueError as exc:
            errors.append(
                CsvValidationErrorItem(
                    dataset="categories",
                    row_number=row_num,
                    field="department_code",
                    message=str(exc),
                )
            )
            continue

        primary_dept_id = known_departments.get(primary_dept_code)
        if primary_dept_id is None:
            errors.append(
                CsvValidationErrorItem(
                    dataset="categories",
                    row_number=row_num,
                    field="department_code",
                    message=f"Referenced department_code '{primary_dept_code}' does not exist.",
                )
            )
            continue

        raw_priority = row.get("priority", "")
        priority = 10
        if raw_priority:
            parsed_priority = _parse_int_range(
                raw_priority,
                min_value=1,
                max_value=10000,
                dataset="categories",
                row_number=row_num,
                field="priority",
                errors=errors,
            )
            if parsed_priority is None:
                continue
            priority = parsed_priority

        raw_primary_flag = row.get("is_primary", "")
        is_primary = True
        if raw_primary_flag:
            parsed_primary = _parse_bool(
                raw_primary_flag,
                dataset="categories",
                row_number=row_num,
                field="is_primary",
                errors=errors,
            )
            if parsed_primary is None:
                continue
            is_primary = parsed_primary

        parsed_cats.append(cat_record)
        seen_depts_for_cat = {primary_dept_code}
        parsed_maps.append(
            CategoryDepartmentMappingRecord(
                id=uuid4(),
                category_id=cat_record.id,
                department_id=primary_dept_id,
                category_code=cat_record.category_code,
                subcategory_code=cat_record.subcategory_code,
                department_code=primary_dept_code,
                default_assignee=row.get("default_assignee") or None,
                priority=priority,
                is_primary=is_primary,
                is_active=is_active,
                source_version=source_version,
                created_at=now,
                updated_at=now,
            )
        )

        # Optional secondary_department_codes separated by ';' or ','.
        raw_secondary = row.get("secondary_department_codes", "")
        if raw_secondary:
            tokens = [t.strip() for t in raw_secondary.replace(",", ";").split(";") if t.strip()]
            for offset, sec_token in enumerate(tokens, start=1):
                try:
                    sec_code = normalize_master_code(sec_token, field_name="department_code")
                except ValueError as exc:
                    errors.append(
                        CsvValidationErrorItem(
                            dataset="categories",
                            row_number=row_num,
                            field="secondary_department_codes",
                            message=str(exc),
                        )
                    )
                    continue
                if sec_code in seen_depts_for_cat:
                    errors.append(
                        CsvValidationErrorItem(
                            dataset="categories",
                            row_number=row_num,
                            field="secondary_department_codes",
                            message=f"Duplicate department mapping '{sec_code}' on category row.",
                        )
                    )
                    continue
                sec_dept_id = known_departments.get(sec_code)
                if sec_dept_id is None:
                    errors.append(
                        CsvValidationErrorItem(
                            dataset="categories",
                            row_number=row_num,
                            field="secondary_department_codes",
                            message=f"Referenced department_code '{sec_code}' does not exist.",
                        )
                    )
                    continue
                seen_depts_for_cat.add(sec_code)
                parsed_maps.append(
                    CategoryDepartmentMappingRecord(
                        id=uuid4(),
                        category_id=cat_record.id,
                        department_id=sec_dept_id,
                        category_code=cat_record.category_code,
                        subcategory_code=cat_record.subcategory_code,
                        department_code=sec_code,
                        default_assignee=None,
                        priority=priority + (offset * 10),
                        is_primary=False,
                        is_active=is_active,
                        source_version=source_version,
                        created_at=now,
                        updated_at=now,
                    )
                )

    return parsed_cats, parsed_maps, len(rows)


def _parse_explicit_mappings_csv(
    raw_csv: str,
    *,
    source_version: str,
    now: datetime,
    max_file_size: int,
    max_rows: int,
    known_departments: dict[str, UUID],
    known_categories: dict[tuple[str, str], UUID],
    errors: list[CsvValidationErrorItem],
) -> tuple[list[CategoryDepartmentMappingRecord], int]:
    rows, header_ok = _read_csv_rows(
        raw_csv,
        dataset="mappings",
        required_headers=MAPPING_REQUIRED_HEADERS,
        max_file_size=max_file_size,
        max_rows=max_rows,
        errors=errors,
    )
    if not header_ok:
        return [], 0

    parsed: list[CategoryDepartmentMappingRecord] = []
    seen_pairs: set[tuple[str, str, str]] = set()
    primary_seen_for_cat: set[tuple[str, str]] = set()

    for row_num, row in rows:
        try:
            cat_code = normalize_master_code(row["category_code"], field_name="category_code")
            dept_code = normalize_master_code(row["department_code"], field_name="department_code")
            raw_sub = row.get("subcategory_code", "")
            sub_code = (
                normalize_master_code(raw_sub, field_name="subcategory_code") if raw_sub else None
            )
        except ValueError as exc:
            errors.append(
                CsvValidationErrorItem(
                    dataset="mappings",
                    row_number=row_num,
                    field="code",
                    message=str(exc),
                )
            )
            continue

        pair_key = (cat_code, sub_code or "", dept_code)
        if pair_key in seen_pairs:
            errors.append(
                CsvValidationErrorItem(
                    dataset="mappings",
                    row_number=row_num,
                    field="row",
                    message=f"Duplicate mapping for {cat_code} -> {dept_code}.",
                )
            )
            continue
        seen_pairs.add(pair_key)

        cat_id = known_categories.get((cat_code, sub_code or ""))
        if cat_id is None:
            errors.append(
                CsvValidationErrorItem(
                    dataset="mappings",
                    row_number=row_num,
                    field="category_code",
                    message=f"Referenced category '{cat_code}' does not exist.",
                )
            )
            continue

        dept_id = known_departments.get(dept_code)
        if dept_id is None:
            errors.append(
                CsvValidationErrorItem(
                    dataset="mappings",
                    row_number=row_num,
                    field="department_code",
                    message=f"Referenced department_code '{dept_code}' does not exist.",
                )
            )
            continue

        priority = _parse_int_range(
            row["priority"],
            min_value=1,
            max_value=10000,
            dataset="mappings",
            row_number=row_num,
            field="priority",
            errors=errors,
        )
        is_primary = _parse_bool(
            row["is_primary"],
            dataset="mappings",
            row_number=row_num,
            field="is_primary",
            errors=errors,
        )
        is_active = _parse_bool(
            row["is_active"],
            dataset="mappings",
            row_number=row_num,
            field="is_active",
            errors=errors,
        )
        if priority is None or is_primary is None or is_active is None:
            continue

        if is_primary and is_active:
            cat_key = (cat_code, sub_code or "")
            if cat_key in primary_seen_for_cat:
                errors.append(
                    CsvValidationErrorItem(
                        dataset="mappings",
                        row_number=row_num,
                        field="is_primary",
                        message=f"Category '{cat_code}' has multiple active primary mappings.",
                    )
                )
                continue
            primary_seen_for_cat.add(cat_key)

        parsed.append(
            CategoryDepartmentMappingRecord(
                id=uuid4(),
                category_id=cat_id,
                department_id=dept_id,
                category_code=cat_code,
                subcategory_code=sub_code,
                department_code=dept_code,
                default_assignee=row.get("default_assignee") or None,
                priority=priority,
                is_primary=is_primary,
                is_active=is_active,
                source_version=source_version,
                created_at=now,
                updated_at=now,
            )
        )

    return parsed, len(rows)


def parse_master_data_csvs(
    *,
    departments_csv: str | None,
    categories_csv: str | None,
    mappings_csv: str | None,
    source_version: str,
    now: datetime,
    max_file_size: int,
    max_rows: int,
    existing_departments: dict[str, UUID] | None = None,
    existing_categories: dict[tuple[str, str], UUID] | None = None,
) -> ParsedMasterDataBatch:
    """Parse and cross-validate department, category, and optional mapping CSV payloads."""
    if not departments_csv and not categories_csv and not mappings_csv:
        raise ValidationAppError(
            "At least one CSV dataset (departments_csv, categories_csv, or mappings_csv) "
            "must be provided.",
            code="empty_master_data_payload",
        )

    errors: list[CsvValidationErrorItem] = []
    known_depts: dict[str, UUID] = dict(existing_departments or {})
    known_cats: dict[tuple[str, str], UUID] = dict(existing_categories or {})

    depts: list[DepartmentRecord] = []
    depts_parsed = 0
    if departments_csv is not None:
        depts, depts_parsed = _parse_departments_csv(
            departments_csv,
            source_version=source_version,
            now=now,
            max_file_size=max_file_size,
            max_rows=max_rows,
            errors=errors,
        )
        for dept in depts:
            known_depts.setdefault(dept.department_code, dept.id)

    cats: list[GrievanceCategoryRecord] = []
    maps: list[CategoryDepartmentMappingRecord] = []
    cats_parsed = 0
    if categories_csv is not None:
        cats, inline_maps, cats_parsed = _parse_categories_and_inline_mappings(
            categories_csv,
            source_version=source_version,
            now=now,
            max_file_size=max_file_size,
            max_rows=max_rows,
            known_departments=known_depts,
            errors=errors,
        )
        for cat in cats:
            known_cats[(cat.category_code, cat.subcategory_code or "")] = cat.id
        maps.extend(inline_maps)

    maps_parsed = len(maps)
    if mappings_csv is not None:
        explicit_maps, explicit_count = _parse_explicit_mappings_csv(
            mappings_csv,
            source_version=source_version,
            now=now,
            max_file_size=max_file_size,
            max_rows=max_rows,
            known_departments=known_depts,
            known_categories=known_cats,
            errors=errors,
        )
        # Merge deduplicating (category_id, department_id) while keeping explicit overrides.
        by_key: dict[tuple[UUID, UUID], CategoryDepartmentMappingRecord] = {
            (item.category_id, item.department_id): item for item in maps
        }
        for item in explicit_maps:
            by_key[(item.category_id, item.department_id)] = item
        maps = list(by_key.values())
        maps_parsed += explicit_count

    return ParsedMasterDataBatch(
        departments=tuple(depts),
        categories=tuple(cats),
        mappings=tuple(maps),
        errors=tuple(errors),
        departments_parsed=depts_parsed,
        categories_parsed=cats_parsed,
        mappings_parsed=maps_parsed,
    )
