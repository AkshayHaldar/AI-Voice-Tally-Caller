"""Do-Not-Call (DNC) registry backed by `data/dnc.csv` with normalized phone matching."""

from __future__ import annotations

import csv
import re
from datetime import UTC, datetime
from pathlib import Path

from dani_voice.utils.phone import normalize_indian_phone

DEFAULT_DNC_PATH = Path("data/dnc.csv")
_DNC_HEADERS = ["phone_e164", "reason", "added_at", "source_call_id"]

_OPT_OUT_PHRASES = (
    "not interested",
    "no interest",
    "stop calling",
    "stop calling me",
    "do not call",
    "don't call",
    "dont call",
    "do not call again",
    "don't call again",
    "dont call again",
    "never call",
    "remove my number",
    "wrong number",
    "galat number",
    "mat call karo",
    "call mat karo",
    "dobara call mat",
    "dobara mat call",
    "phone mat karo",
    "band karo call",
    "intrested nahi",
    "interested nahi",
    "property nahi chahiye",
    "flat nahi chahiye",
)
_OPT_OUT_WS_RE = re.compile(r"\s+")


def is_opt_out_message(text: str) -> bool:
    """Return True when caller utterance explicitly opts out or asks not to be called again."""
    if not text:
        return False
    lowered = _OPT_OUT_WS_RE.sub(" ", text.strip().lower())
    return any(phrase in lowered for phrase in _OPT_OUT_PHRASES)


class DNCRegistry:
    """Manages normalized Do-Not-Call numbers persisted in `data/dnc.csv`."""

    def __init__(self, csv_path: Path | str = DEFAULT_DNC_PATH) -> None:
        self.csv_path = Path(csv_path)

    def _load_entries(self) -> dict[str, dict[str, str]]:
        """Read all DNC entries keyed by normalized `+91XXXXXXXXXX`."""
        entries: dict[str, dict[str, str]] = {}
        if not self.csv_path.is_file():
            return entries
        with self.csv_path.open("r", encoding="utf-8-sig", newline="") as fh:
            reader = csv.DictReader(fh)
            for row in reader:
                raw_phone = (
                    row.get("phone_e164")
                    or row.get("phone")
                    or row.get("number")
                    or ""
                )
                normalized = normalize_indian_phone(raw_phone)
                if not normalized:
                    continue
                entries[normalized] = {
                    "phone_e164": normalized,
                    "reason": (row.get("reason") or "dnc").strip(),
                    "added_at": (row.get("added_at") or "").strip(),
                    "source_call_id": (row.get("source_call_id") or "").strip(),
                }
        return entries

    def all_numbers(self) -> set[str]:
        """Return the set of normalized `+91XXXXXXXXXX` numbers on the DNC list."""
        return set(self._load_entries().keys())

    def is_dnc(self, phone: str | None) -> bool:
        """Check if a phone number (in any Indian format) is on the DNC list."""
        normalized = normalize_indian_phone(phone)
        if not normalized:
            return False
        return normalized in self._load_entries()

    def add(
        self,
        phone: str,
        *,
        reason: str = "opt_out",
        source_call_id: str | None = None,
    ) -> bool:
        """Add a normalized phone number to `data/dnc.csv` if not already present.

        Returns:
            True if a new number was added, False if invalid or already present.
        """
        normalized = normalize_indian_phone(phone)
        if not normalized:
            return False

        entries = self._load_entries()
        if normalized in entries:
            return False

        entries[normalized] = {
            "phone_e164": normalized,
            "reason": reason.strip() or "opt_out",
            "added_at": datetime.now(UTC).isoformat(),
            "source_call_id": (source_call_id or "").strip(),
        }
        self.csv_path.parent.mkdir(parents=True, exist_ok=True)
        with self.csv_path.open("w", encoding="utf-8", newline="") as fh:
            writer = csv.DictWriter(fh, fieldnames=_DNC_HEADERS)
            writer.writeheader()
            for row in entries.values():
                writer.writerow(row)
        return True
