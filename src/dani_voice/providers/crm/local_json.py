"""Local JSON + SQLite LeadStore adapter for offline dev and testing."""

from __future__ import annotations

import json
from pathlib import Path

from dani_voice.models.lead import CallSheetRow, Lead, SiteVisitBooking
from dani_voice.providers.base import LeadStore
from dani_voice.providers.crm.backup import DEFAULT_BACKUP_PATH, BackupLeadQueue
from dani_voice.storage.dnc import DNCRegistry
from dani_voice.storage.sqlite_store import SQLiteLeadStore


class LocalJsonCRMProvider(LeadStore):
    """Stores leads in a local JSON file (plus optional SQLite & call-row backup)."""

    provider_name = "local_json"

    def __init__(
        self,
        json_path: Path | str = Path("data/leads.local.json"),
        *,
        backup_path: Path | str = DEFAULT_BACKUP_PATH,
        sqlite_store: SQLiteLeadStore | None = None,
        dnc_registry: DNCRegistry | None = None,
    ) -> None:
        self.json_path = Path(json_path)
        self.backup_queue = BackupLeadQueue(backup_path)
        self.sqlite_store = sqlite_store
        self.dnc_registry = dnc_registry

    def _load_leads(self) -> list[Lead]:
        if not self.json_path.is_file():
            return []
        raw = json.loads(self.json_path.read_text(encoding="utf-8"))
        return [Lead.model_validate(item) for item in raw]

    def _save_leads(self, leads: list[Lead]) -> None:
        self.json_path.parent.mkdir(parents=True, exist_ok=True)
        payload = [lead.model_dump(mode="json") for lead in leads]
        self.json_path.write_text(
            json.dumps(payload, indent=2, ensure_ascii=False),
            encoding="utf-8",
        )

    async def get_lead(self, lead_id: str) -> Lead | None:
        for lead in self._load_leads():
            if lead.lead_id == lead_id:
                return lead
        if self.sqlite_store is not None:
            row = self.sqlite_store.get_by_lead_id(lead_id)
            return self.sqlite_store._row_to_lead(row) if row else None
        return None

    async def list_pending_outbound_leads(self, limit: int = 20) -> list[Lead]:
        if self.sqlite_store is not None:
            leads = self.sqlite_store.list_pending_leads(limit=limit)
        else:
            leads = [
                lead
                for lead in self._load_leads()
                if lead.compliance.consent_to_call
                and not lead.compliance.dnd
                and lead.qualification.status == "new"
            ][:limit]
        if self.dnc_registry is not None:
            leads = [lead for lead in leads if not self.dnc_registry.is_dnc(lead.contact.phone_e164)]
        return leads

    async def update_lead(self, lead: Lead) -> None:
        leads = self._load_leads()
        replaced = False
        for idx, existing in enumerate(leads):
            if existing.lead_id == lead.lead_id:
                leads[idx] = lead
                replaced = True
                break
        if not replaced:
            leads.append(lead)
        self._save_leads(leads)

    async def mark_dnd(self, lead_id: str, reason: str) -> None:
        leads = self._load_leads()
        for lead in leads:
            if lead.lead_id == lead_id:
                lead.compliance.dnd = True
                lead.compliance.dnd_reason = reason
                lead.qualification.status = "not_interested"
                if self.dnc_registry is not None:
                    self.dnc_registry.add(lead.contact.phone_e164, reason=reason)
                break
        self._save_leads(leads)
        if self.sqlite_store is not None:
            self.sqlite_store.update_status(lead_id, "not_interested", dnd=True, dnd_reason=reason)

    async def record_site_visit(self, lead_id: str, booking: SiteVisitBooking) -> None:
        leads = self._load_leads()
        for lead in leads:
            if lead.lead_id == lead_id:
                lead.site_visit = booking
                lead.qualification.status = "visit_booked"
                break
        self._save_leads(leads)
        if self.sqlite_store is not None:
            self.sqlite_store.update_status(lead_id, "done")

    async def record_call_row(self, row: CallSheetRow) -> None:
        self.backup_queue.append_row(row)

    async def health_check(self) -> tuple[bool, str]:
        return True, f"LocalJsonCRMProvider ready ({self.json_path})"
