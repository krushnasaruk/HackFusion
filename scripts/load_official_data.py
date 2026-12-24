"""Load the official Nanded district CSV files into the configured database.

Run from the backend directory so that backend/.env is used:
    .venv/bin/python ../scripts/load_official_data.py [--dry-run]
"""

from __future__ import annotations

import argparse
import asyncio
import sys
from pathlib import Path

ROOT_DIR = Path(__file__).resolve().parents[1]
if str(ROOT_DIR / "backend") not in sys.path:
    sys.path.insert(0, str(ROOT_DIR / "backend"))

from app.api.container import build_default_container  # noqa: E402
from app.core.config import Settings  # noqa: E402
from app.master_data.official_dataset import (  # noqa: E402
    convert_categories,
    convert_departments,
    convert_history,
)
from app.schemas.historical import HistoricalImportRequest  # noqa: E402
from app.schemas.master_data import MasterDataImportRequest  # noqa: E402

ACTOR_ID = "official-data-loader"


async def load(data_dir: Path, *, source_version: str, dry_run: bool) -> bool:
    """Validate every file, then import; return False when any row is rejected."""

    def read(name: str) -> str:
        return (data_dir / name).read_text(encoding="utf-8-sig")

    container = build_default_container(Settings())
    try:
        master_request = MasterDataImportRequest(
            departments_csv=convert_departments(read("department_directory.csv")),
            categories_csv=convert_categories(read("grievance_category_master.csv")),
            source_version=source_version,
            update_strategy="overwrite",
            dry_run=dry_run,
        )
        master = await container.master_data_service.validate_or_import(
            master_request, actor_id=ACTOR_ID
        )
        print(master.model_dump_json(indent=2))
        if not master.valid:
            return False

        history_request = HistoricalImportRequest(
            csv_content=convert_history(read("mock_grievance_history.csv")),
            source_version=source_version,
            filename="mock_grievance_history.csv",
            update_strategy="overwrite",
            validate_categories=not dry_run,
        )
        history = await container.historical_import_service.validate_or_import(
            history_request, actor_id=ACTOR_ID, dry_run=dry_run
        )
        print(history.model_dump_json(indent=2))
        return history.valid
    finally:
        await container.aclose()


def main() -> int:
    """Parse arguments and run the loader."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--data-dir", type=Path, default=ROOT_DIR / "datasets" / "official")
    parser.add_argument("--source-version", default="nanded-official-v1")
    parser.add_argument("--dry-run", action="store_true")
    args = parser.parse_args()
    ok = asyncio.run(load(args.data_dir, source_version=args.source_version, dry_run=args.dry_run))
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
