"""Local JSONL backup queue for failed Google Sheets writes (`data/leads_backup.jsonl`)."""

from __future__ import annotations

import json
from pathlib import Path

from dani_voice.models.lead import CallSheetRow
from dani_voice.utils.masking import scrub_phones_in_text

DEFAULT_BACKUP_PATH = Path("data/leads_backup.jsonl")


class BackupLeadQueue:
    """Append-only JSONL fallback store when Google Sheets API is unreachable."""

    def __init__(self, backup_path: Path | str = DEFAULT_BACKUP_PATH) -> None:
        self.backup_path = Path(backup_path)

    def append_row(self, row: CallSheetRow) -> Path:
        """Append a masked `CallSheetRow` to `data/leads_backup.jsonl` if not already queued."""
        existing = self.load_rows()
        existing_keys = {item.dedup_key() for item in existing}
        if row.dedup_key() not in existing_keys:
            self.backup_path.parent.mkdir(parents=True, exist_ok=True)
            payload = row.model_dump(mode="json")
            payload["masked_phone"] = scrub_phones_in_text(payload.get("masked_phone", ""))
            with self.backup_path.open("a", encoding="utf-8") as fh:
                fh.write(json.dumps(payload, ensure_ascii=False) + "\n")
        return self.backup_path

    def load_rows(self) -> list[CallSheetRow]:
        """Load all pending rows from the JSONL backup file."""
        if not self.backup_path.is_file():
            return []
        rows: list[CallSheetRow] = []
        for raw_line in self.backup_path.read_text(encoding="utf-8").splitlines():
            line = raw_line.strip()
            if not line:
                continue
            rows.append(CallSheetRow.model_validate(json.loads(line)))
        return rows

    def rewrite_rows(self, remaining: list[CallSheetRow]) -> None:
        """Rewrite the backup file with only rows that have not yet been synced."""
        if not remaining:
            if self.backup_path.is_file():
                self.backup_path.write_text("", encoding="utf-8")
            return
        self.backup_path.parent.mkdir(parents=True, exist_ok=True)
        lines = [
            json.dumps(row.model_dump(mode="json"), ensure_ascii=False)
            for row in remaining
        ]
        self.backup_path.write_text("\n".join(lines) + "\n", encoding="utf-8")
