"""CLI script to validate and convert a Properties CSV into `knowledge/properties.json`.

Usage:
    python scripts/import_properties.py --csv data/properties.sample.csv
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[1]
SRC_DIR = PROJECT_ROOT / "src"
if str(SRC_DIR) not in sys.path:
    sys.path.insert(0, str(SRC_DIR))

from dani_voice.importers.properties_csv import (
    DEFAULT_PROPERTIES_JSON_PATH,
    PropertyImportError,
    import_properties_csv,
)


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Convert a Properties CSV to knowledge/properties.json with validation."
    )
    parser.add_argument("--csv", required=True, help="Path to source Properties CSV file.")
    parser.add_argument(
        "--out",
        default=str(DEFAULT_PROPERTIES_JSON_PATH),
        help="Destination JSON path (default: knowledge/properties.json).",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Validate rows without overwriting the output JSON.",
    )
    args = parser.parse_args()

    try:
        projects = import_properties_csv(
            args.csv,
            output_json_path=args.out,
            dry_run=args.dry_run,
        )
    except PropertyImportError as exc:
        print(str(exc), file=sys.stderr)
        return 1

    action = "Validated" if args.dry_run else "Wrote"
    print(f"{action} {len(projects)} project(s) -> {args.out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
