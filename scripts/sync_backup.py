"""Push backed-up rows from `data/leads_backup.jsonl` to Google Sheets without duplicates.

Usage:
    python scripts/sync_backup.py
"""

from __future__ import annotations

import argparse
import asyncio
import sys
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[1]
SRC_DIR = PROJECT_ROOT / "src"
if str(SRC_DIR) not in sys.path:
    sys.path.insert(0, str(SRC_DIR))

from dani_voice.config import ConfigurationError, load_settings
from dani_voice.providers.crm.google_sheets import GoogleSheetsLeadStore


async def _run_sync(backup_path: str | None) -> int:
    try:
        settings = load_settings()
    except ConfigurationError as exc:
        print(f"Configuration error:\n{exc}", file=sys.stderr)
        return 1

    store = GoogleSheetsLeadStore(
        spreadsheet_id=settings.google_sheets_id,
        service_account_json_path=settings.google_service_account_json_path,
        worksheet_name=settings.google_sheets_worksheet,
        backup_path=backup_path or settings.leads_backup_path,
    )
    pushed, skipped, remaining = await store.sync_backup_rows()
    print(f"Backup sync: pushed={pushed}, skipped_duplicates={skipped}, remaining={remaining}")
    return 0 if remaining == 0 else 1


def main() -> int:
    parser = argparse.ArgumentParser(description="Sync backed-up JSONL call rows to Google Sheets.")
    parser.add_argument("--backup", default=None, help="Optional override path to leads_backup.jsonl.")
    args = parser.parse_args()
    return asyncio.run(_run_sync(args.backup))


if __name__ == "__main__":
    raise SystemExit(main())
