"""UTF-8/BOM and Devanagari-safe Leads CSV importer with DNC, consent, and dedup checks."""

from __future__ import annotations

import csv
import json
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from dani_voice.storage.dnc import DNCRegistry
from dani_voice.storage.sqlite_store import SQLiteLeadStore
from dani_voice.utils.phone import normalize_indian_phone

DEFAULT_MAPPING_PATH = Path("config/leads_csv_mapping.json")
DEFAULT_CLEAN_PATH = Path("data/leads_clean.csv")
DEFAULT_REJECTED_PATH = Path("data/rejected_leads.csv")

CANONICAL_LEAD_FIELDS: tuple[str, ...] = (
    "name",
    "phone",
    "source",
    "enquiry_property",
    "enquiry_date",
    "consent_source",
    "preferred_language",
)


@dataclass
class ImportSummary:
    """Counts produced by a Leads CSV import (or dry run)."""

    total: int = 0
    valid: int = 0
    duplicates: int = 0
    invalid: int = 0
    missing_consent: int = 0
    on_dnc: int = 0
    newly_queued_sqlite: int = 0
    already_known_sqlite: int = 0
    dry_run: bool = False


def load_column_mapping(mapping_path: Path | str | None = None) -> dict[str, list[str]]:
    """Load configurable CSV column mapping JSON into canonical -> candidate header list."""
    target = Path(mapping_path) if mapping_path else DEFAULT_MAPPING_PATH
    if not target.is_file():
        return {field: [field] for field in CANONICAL_LEAD_FIELDS}
    raw: dict[str, Any] = json.loads(target.read_text(encoding="utf-8-sig"))
    mapping: dict[str, list[str]] = {}
    for field in CANONICAL_LEAD_FIELDS:
        val = raw.get(field, [field])
        if isinstance(val, str):
            mapping[field] = [val]
        elif isinstance(val, list):
            mapping[field] = [str(item) for item in val]
        else:
            mapping[field] = [field]
    return mapping


def _resolve_fieldnames(
    csv_headers: list[str],
    mapping: dict[str, list[str]],
) -> dict[str, str | None]:
    normalized_headers = {h.strip().lower(): h for h in csv_headers if h}
    resolved: dict[str, str | None] = {}
    for canonical, candidates in mapping.items():
        found: str | None = None
        for cand in candidates:
            key = cand.strip().lower()
            if key in normalized_headers:
                found = normalized_headers[key]
                break
        resolved[canonical] = found
    return resolved


def _normalize_language(raw_lang: str) -> str:
    lowered = raw_lang.strip().lower()
    if lowered in {"hi", "hindi", "hin", "हिंदी"}:
        return "hi"
    if lowered in {"en", "eng", "english"}:
        return "en"
    return "hinglish"


def import_leads_csv(
    csv_path: Path | str,
    *,
    mapping_path: Path | str | None = DEFAULT_MAPPING_PATH,
    clean_output_path: Path | str = DEFAULT_CLEAN_PATH,
    rejected_output_path: Path | str = DEFAULT_REJECTED_PATH,
    dnc_csv_path: Path | str = Path("data/dnc.csv"),
    sqlite_db_path: Path | str | None = Path("data/leads.db"),
    dry_run: bool = False,
) -> ImportSummary:
    """Validate, normalize, deduplicate, and import leads from a CSV file.

    - Handles UTF-8 with BOM (`utf-8-sig`) and Devanagari text.
    - Normalizes Indian phone numbers to `+91XXXXXXXXXX`.
    - Drops invalid and duplicate numbers.
    - Rejects rows without `consent_source` into `data/rejected_leads.csv` with a `reason` column.
    - Skips DNC numbers from `data/dnc.csv` using normalized matching.
    - Writes clean rows to `data/leads_clean.csv` and upserts idempotently into SQLite.
    """
    source_path = Path(csv_path)
    if not source_path.is_file():
        raise FileNotFoundError(f"Leads CSV file not found: {source_path}")

    mapping = load_column_mapping(mapping_path)
    dnc_registry = DNCRegistry(dnc_csv_path)
    dnc_numbers = dnc_registry.all_numbers()

    summary = ImportSummary(dry_run=dry_run)
    seen_phones: set[str] = set()
    clean_rows: list[dict[str, str]] = []
    rejected_rows: list[dict[str, str]] = []

    with source_path.open("r", encoding="utf-8-sig", newline="") as fh:
        reader = csv.DictReader(fh)
        headers = list(reader.fieldnames or [])
        col_map = _resolve_fieldnames(headers, mapping)

        for raw_row in reader:
            if not any((val or "").strip() for val in raw_row.values()):
                continue
            summary.total += 1
            extracted = {
                field: (raw_row.get(col_name) or "").strip() if col_name else ""
                for field, col_name in col_map.items()
            }

            if not extracted["consent_source"]:
                summary.missing_consent += 1
                rejected_rows.append(
                    {
                        **extracted,
                        "reason": "missing_consent_source",
                    }
                )
                continue

            normalized_phone = normalize_indian_phone(extracted["phone"])
            if not normalized_phone:
                summary.invalid += 1
                continue

            if normalized_phone in seen_phones:
                summary.duplicates += 1
                continue
            seen_phones.add(normalized_phone)

            if normalized_phone in dnc_numbers:
                summary.on_dnc += 1
                continue

            clean_row = {
                "lead_id": f"lead_{normalized_phone.removeprefix('+91')}",
                "name": extracted["name"] or "Lead",
                "phone": normalized_phone,
                "source": extracted["source"] or "csv_import",
                "enquiry_property": extracted["enquiry_property"],
                "enquiry_date": extracted["enquiry_date"],
                "consent_source": extracted["consent_source"],
                "preferred_language": _normalize_language(extracted["preferred_language"]),
            }
            clean_rows.append(clean_row)
            summary.valid += 1

    if dry_run:
        return summary

    clean_path = Path(clean_output_path)
    clean_path.parent.mkdir(parents=True, exist_ok=True)
    clean_headers = ["lead_id", *CANONICAL_LEAD_FIELDS]
    with clean_path.open("w", encoding="utf-8", newline="") as fh:
        writer = csv.DictWriter(fh, fieldnames=clean_headers)
        writer.writeheader()
        writer.writerows(clean_rows)

    rejected_path = Path(rejected_output_path)
    rejected_path.parent.mkdir(parents=True, exist_ok=True)
    rejected_headers = [*CANONICAL_LEAD_FIELDS, "reason"]
    with rejected_path.open("w", encoding="utf-8", newline="") as fh:
        writer = csv.DictWriter(fh, fieldnames=rejected_headers)
        writer.writeheader()
        writer.writerows(rejected_rows)

    if sqlite_db_path is not None:
        sqlite_store = SQLiteLeadStore(sqlite_db_path)
        for row in clean_rows:
            inserted, _status = sqlite_store.upsert_lead_from_csv(
                lead_id=row["lead_id"],
                name=row["name"],
                phone_e164=row["phone"],
                source=row["source"],
                enquiry_property=row["enquiry_property"],
                enquiry_date=row["enquiry_date"],
                consent_source=row["consent_source"],
                preferred_language=row["preferred_language"],
            )
            if inserted:
                summary.newly_queued_sqlite += 1
            else:
                summary.already_known_sqlite += 1

    return summary
