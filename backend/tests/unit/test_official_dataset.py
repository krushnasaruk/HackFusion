"""The official district CSV files must load completely and keep every policy flag."""

from __future__ import annotations

import csv
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest

from app.ai.providers.mock import _extract_location_slots, _pick_category_from_candidates
from app.historical.csv_importer import parse_historical_csv
from app.master_data.csv_importer import parse_master_data_csvs
from app.master_data.official_dataset import (
    convert_categories,
    convert_departments,
    convert_history,
)
from app.models.category_labels import category_labels
from app.models.enums import Language

pytestmark = pytest.mark.unit

DATA_DIR = Path(__file__).resolve().parents[3] / "datasets" / "official"


def _read(name: str) -> str:
    return (DATA_DIR / name).read_text(encoding="utf-8-sig")


def _sheet(name: str) -> list[dict[str, str]]:
    return list(csv.DictReader(_read(name).splitlines()))


def _candidates() -> list[dict[str, Any]]:
    converted = convert_categories(_read("grievance_category_master.csv"))
    return [dict(row) for row in csv.DictReader(converted.splitlines())]


def test_master_data_keeps_every_row_and_policy_flag() -> None:
    batch = parse_master_data_csvs(
        departments_csv=convert_departments(_read("department_directory.csv")),
        categories_csv=convert_categories(_read("grievance_category_master.csv")),
        mappings_csv=None,
        source_version="test",
        now=datetime(2026, 12, 23, tzinfo=UTC),
        max_file_size=2_000_000,
        max_rows=5000,
    )

    assert batch.errors == ()
    assert len(batch.departments) == 20
    assert len(batch.categories) == len(batch.mappings) == 30

    by_code = {item.category_code: item for item in batch.categories}
    for row in _sheet("grievance_category_master.csv"):
        category = by_code[row["category_id"].lower()]
        sensitive = row["sensitive"] == "True"
        assert category.is_sensitive is sensitive
        assert category.requires_identity_hiding is (row["identity_hiding"] == "True")
        assert category.auto_resolution_allowed is (row["auto_resolution_allowed"] == "True")
        assert category.requires_human_review is sensitive
        assert category.default_sla_days == int(row["sla_days"])


def test_history_loads_all_cases_with_status_and_sensitivity() -> None:
    parsed = parse_historical_csv(
        convert_history(_read("mock_grievance_history.csv")),
        source_version="test",
        max_file_size=5_000_000,
        max_rows=5000,
        now=datetime(2026, 12, 23, tzinfo=UTC),
    )

    assert parsed.errors == ()
    assert len(parsed.cases) == 800
    sheet = _sheet("mock_grievance_history.csv")
    expected_sensitive = sum(row["sensitive"] == "True" for row in sheet)
    assert sum(case.is_sensitive for case in parsed.cases) == expected_sensitive
    finished = sum(bool(row["resolution_date"]) for row in sheet)
    assert sum(case.resolved_at is not None for case in parsed.cases) == finished


def test_converter_rejects_missing_columns_and_unknown_flags() -> None:
    with pytest.raises(ValueError, match="missing columns"):
        convert_departments("department_id\nD001\n")
    broken = _read("grievance_category_master.csv").replace(",True,", ",maybe,", 1)
    with pytest.raises(ValueError, match="Expected True or False"):
        convert_categories(broken)


def test_every_official_category_has_hindi_and_marathi_labels() -> None:
    for candidate in _candidates():
        labels = category_labels(candidate["category_name"])
        for language in (Language.HI, Language.MR):
            assert any("\u0900" <= char <= "\u097f" for char in labels[language])
    assert category_labels("Unlisted")[Language.MR] == "Unlisted"


@pytest.mark.parametrize(
    ("text", "code"),
    [
        ("Big potholes on the main road near Loha market", "c001"),
        ("No water on Station Road for four days", "c004"),
        ("The municipal corporation did not pick up garbage", "c006"),
        ("आमच्या गावात पाच दिवसांपासून पाणी येत नाही", "c004"),
        ("हमारी गली में नाली बंद है", "c008"),
        ("रस्त्यावर मोठे खड्डे पडले आहेत", "c001"),
        ("A man is harassing women near the bus stand", "c017"),
        ("शाळेजवळ उघडी तार लटकत आहे", "c010"),
    ],
)
def test_mock_ai_suggests_official_categories(text: str, code: str) -> None:
    category, confidence, _, _ = _pick_category_from_candidates(text, _candidates())
    assert category is not None
    assert category["category_code"] == code
    assert confidence == 0.88


def test_mock_ai_finds_taluka_and_place() -> None:
    english = _extract_location_slots("Streetlight broken near Shivaji Nagar in Mukhed")
    assert (english.locality, english.taluka) == ("Shivaji Nagar", "Mukhed")
    assert _extract_location_slots("किनवटमध्ये पाणी नाही").taluka == "Kinwat"
    assert _extract_location_slots("कचरा उचलला नाही").taluka is None
