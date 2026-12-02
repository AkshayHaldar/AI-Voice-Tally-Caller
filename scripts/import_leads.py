"""CLI script to validate, normalize, deduplicate, and import Leads CSV files.

Usage:
    python scripts/import_leads.py --csv data/leads.sample.csv --dry-run
    python scripts/import_leads.py --csv data/leads.sample.csv
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[1]
SRC_DIR = PROJECT_ROOT / "src"
if str(SRC_DIR) not in sys.path:
    sys.path.insert(0, str(SRC_DIR))

from dani_voice.importers.leads_csv import (
    DEFAULT_CLEAN_PATH,
    DEFAULT_MAPPING_PATH,
    DEFAULT_REJECTED_PATH,
    import_leads_csv,
)


def main() -> int:
    parser = argparse.ArgumentParser(description="Import and clean a Dani Enterprises Leads CSV.")
    parser.add_argument("--csv", required=True, help="Path to source Leads CSV file.")
    parser.add_argument(
        "--mapping",
        default=str(DEFAULT_MAPPING_PATH),
        help="Path to column mapping JSON file.",
    )
    parser.add_argument(
        "--clean-out",
        default=str(DEFAULT_CLEAN_PATH),
        help="Path for cleaned leads CSV output.",
    )
    parser.add_argument(
        "--rejected-out",
        default=str(DEFAULT_REJECTED_PATH),
        help="Path for missing-consent rejected leads CSV.",
    )
    parser.add_argument("--dnc", default="data/dnc.csv", help="Path to DNC CSV file.")
    parser.add_argument("--db", default="data/leads.db", help="Path to SQLite leads DB.")
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Validate and print summary without writing output files or SQLite.",
    )
    args = parser.parse_args()

    summary = import_leads_csv(
        args.csv,
        mapping_path=args.mapping,
        clean_output_path=args.clean_out,
        rejected_output_path=args.rejected_out,
        dnc_csv_path=args.dnc,
        sqlite_db_path=args.db,
        dry_run=args.dry_run,
    )

    mode = "DRY RUN" if summary.dry_run else "IMPORT COMPLETE"
    print(f"Leads CSV {mode}")
    print("-" * 40)
    print(f"total          : {summary.total}")
    print(f"valid          : {summary.valid}")
    print(f"duplicates     : {summary.duplicates}")
    print(f"invalid        : {summary.invalid}")
    print(f"missing consent: {summary.missing_consent}")
    print(f"on DNC         : {summary.on_dnc}")
    if not summary.dry_run:
        print(f"sqlite new     : {summary.newly_queued_sqlite}")
        print(f"sqlite existing: {summary.already_known_sqlite}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
