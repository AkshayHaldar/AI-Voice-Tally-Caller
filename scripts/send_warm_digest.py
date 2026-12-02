"""Send the daily digest of pending WARM leads via the configured Notifier.

Usage:
    python scripts/send_warm_digest.py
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
from dani_voice.providers.factory import build_notifier
from dani_voice.providers.notifications.formatting import format_warm_digest
from dani_voice.storage.sqlite_store import SQLiteLeadStore


async def _run_digest(*, db_path: str | None, dry_run: bool) -> int:
    try:
        settings = load_settings()
    except ConfigurationError as exc:
        print(f"Configuration error:\n{exc}", file=sys.stderr)
        return 1

    if not settings.warm_digest_enabled:
        print("WARM_DIGEST_ENABLED is false; skipping daily digest.")
        return 0

    sqlite_store = SQLiteLeadStore(db_path or settings.sqlite_db_path)
    warm_leads = sqlite_store.list_pending_warm_digest_leads()
    subject, body = format_warm_digest(
        warm_leads,
        include_full_phone=settings.alert_include_full_phone,
    )
    print(f"Digest prepared for {len(warm_leads)} WARM lead(s).")
    if dry_run or not warm_leads:
        print(body)
        return 0

    notifier = build_notifier(settings)
    await notifier.send_digest(subject, body)
    sqlite_store.mark_warm_digest_sent([str(r["phone_e164"]) for r in warm_leads])
    print(f"Sent WARM digest via '{notifier.provider_name}' and marked {len(warm_leads)} lead(s).")
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description="Send daily digest for WARM leads.")
    parser.add_argument("--db", default=None, help="Optional override path to SQLite DB.")
    parser.add_argument("--dry-run", action="store_true", help="Print digest without sending.")
    args = parser.parse_args()
    return asyncio.run(_run_digest(db_path=args.db, dry_run=args.dry_run))


if __name__ == "__main__":
    raise SystemExit(main())
