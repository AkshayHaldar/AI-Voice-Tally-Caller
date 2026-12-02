"""Properties CSV to `knowledge/properties.json` converter with row-numbered validation."""

from __future__ import annotations

import csv
import json
import re
from pathlib import Path

from dani_voice.models.property import PropertyProject

DEFAULT_PROPERTIES_JSON_PATH = Path("knowledge/properties.json")

REQUIRED_PROPERTY_COLUMNS: tuple[str, ...] = (
    "project_name",
    "location",
    "property_type",
)
EXPECTED_PROPERTY_COLUMNS: tuple[str, ...] = (
    "project_name",
    "location",
    "property_type",
    "bhk",
    "size_sqft",
    "price_min",
    "price_max",
    "possession_date",
    "amenities",
    "status",
)


class PropertyImportError(ValueError):
    """Raised when one or more CSV rows fail property validation."""

    def __init__(self, errors: list[str]) -> None:
        self.errors = errors
        super().__init__("Property CSV validation failed:\n" + "\n".join(f"  - {e}" for e in errors))


def _slugify(text: str) -> str:
    slug = re.sub(r"[^a-z0-9]+", "_", text.strip().lower()).strip("_")
    return slug or "property"


def _split_multi(raw: str) -> list[str]:
    if not raw.strip():
        return []
    return [part.strip() for part in re.split(r"[;|,]", raw) if part.strip()]


def _format_inr_amount(amount: float) -> str:
    if amount >= 10_000_000:
        cr = amount / 10_000_000
        return f"{cr:g} crore"
    if amount >= 100_000:
        lakh = amount / 100_000
        return f"{lakh:g} lakh"
    return f"₹{int(amount):,}"


def _format_price_display(price_min: float | None, price_max: float | None) -> str | None:
    if price_min is None and price_max is None:
        return None
    if price_min is not None and price_max is not None:
        if price_min == price_max:
            return _format_inr_amount(price_min)
        return f"{_format_inr_amount(price_min)} - {_format_inr_amount(price_max)}"
    val = price_min if price_min is not None else price_max
    assert val is not None
    return _format_inr_amount(val)


def import_properties_csv(
    csv_path: Path | str,
    *,
    output_json_path: Path | str = DEFAULT_PROPERTIES_JSON_PATH,
    dry_run: bool = False,
) -> list[PropertyProject]:
    """Validate a Properties CSV and write `knowledge/properties.json`.

    Raises:
        FileNotFoundError: If `csv_path` does not exist.
        PropertyImportError: With row-numbered validation errors when required fields are missing
            or `price_min > price_max`.
    """
    source = Path(csv_path)
    if not source.is_file():
        raise FileNotFoundError(f"Properties CSV file not found: {source}")

    errors: list[str] = []
    projects: list[PropertyProject] = []
    seen_ids: set[str] = set()

    with source.open("r", encoding="utf-8-sig", newline="") as fh:
        reader = csv.DictReader(fh)
        fieldnames = {h.strip() for h in (reader.fieldnames or []) if h}
        missing_headers = [col for col in REQUIRED_PROPERTY_COLUMNS if col not in fieldnames]
        if missing_headers:
            raise PropertyImportError(
                [f"Header row: missing required columns: {', '.join(missing_headers)}"]
            )

        for row_num, raw_row in enumerate(reader, start=2):
            row = {k.strip(): (v or "").strip() for k, v in raw_row.items() if k}
            row_errors: list[str] = []

            for req_col in REQUIRED_PROPERTY_COLUMNS:
                if not row.get(req_col):
                    row_errors.append(f"Row {row_num}: missing required field '{req_col}'")

            price_min: float | None = None
            price_max: float | None = None
            raw_min = row.get("price_min", "")
            raw_max = row.get("price_max", "")
            if raw_min:
                try:
                    price_min = float(raw_min.replace(",", ""))
                    if price_min < 0:
                        row_errors.append(f"Row {row_num}: price_min must be non-negative")
                except ValueError:
                    row_errors.append(f"Row {row_num}: invalid numeric price_min '{raw_min}'")
            if raw_max:
                try:
                    price_max = float(raw_max.replace(",", ""))
                    if price_max < 0:
                        row_errors.append(f"Row {row_num}: price_max must be non-negative")
                except ValueError:
                    row_errors.append(f"Row {row_num}: invalid numeric price_max '{raw_max}'")

            if price_min is not None and price_max is not None and price_min > price_max:
                row_errors.append(
                    f"Row {row_num}: price_min ({price_min}) cannot exceed price_max ({price_max})"
                )

            if row_errors:
                errors.extend(row_errors)
                continue

            project_id = _slugify(row["project_name"])
            if project_id in seen_ids:
                project_id = f"{project_id}_{row_num}"
            seen_ids.add(project_id)

            amenities = _split_multi(row.get("amenities", ""))
            size_sqft = row.get("size_sqft") or None
            status = row.get("status") or None
            highlights = list(amenities)
            if size_sqft:
                highlights.append(f"Size: {size_sqft} sq ft")
            if status:
                highlights.append(f"Status: {status}")

            projects.append(
                PropertyProject(
                    project_id=project_id,
                    name=row["project_name"],
                    micro_market=row["location"],
                    property_types=_split_multi(row["property_type"]),
                    configurations=_split_multi(row.get("bhk", "")),
                    starting_price_display=_format_price_display(price_min, price_max),
                    possession_status=row.get("possession_date") or None,
                    highlights=highlights,
                    size_sqft=size_sqft,
                    price_min=price_min,
                    price_max=price_max,
                    amenities=amenities,
                    status=status,
                )
            )

    if errors:
        raise PropertyImportError(errors)

    if not dry_run:
        out = Path(output_json_path)
        out.parent.mkdir(parents=True, exist_ok=True)
        payload = [p.model_dump(mode="json") for p in projects]
        out.write_text(json.dumps(payload, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")

    return projects
