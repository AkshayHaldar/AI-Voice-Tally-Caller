"""Generic HTTP webhook adapters for LeadStore and Notifier."""

from __future__ import annotations

import httpx

from dani_voice.models.lead import CallSheetRow, Lead, SiteVisitBooking
from dani_voice.providers.base import LeadStore, NotificationEvent, Notifier


class WebhookNotifier(Notifier):
    """Dispatches `NotificationEvent` JSON payloads to a configured HTTP webhook."""

    provider_name = "webhook"

    def __init__(self, webhook_url: str, *, timeout_sec: float = 10.0) -> None:
        self.webhook_url = webhook_url.strip()
        self.timeout_sec = timeout_sec

    async def notify(self, event: NotificationEvent) -> None:
        async with httpx.AsyncClient(timeout=self.timeout_sec) as client:
            resp = await client.post(self.webhook_url, json=event.model_dump(mode="json"))
            resp.raise_for_status()

    async def health_check(self) -> tuple[bool, str]:
        if not self.webhook_url:
            return False, "NOTIFIER_WEBHOOK_URL is not set"
        return True, f"Webhook notifier configured ({self.webhook_url})"


class WebhookCRMProvider(LeadStore):
    """Minimal HTTP webhook LeadStore adapter forwarding call rows and updates."""

    provider_name = "webhook"

    def __init__(self, webhook_url: str = "", *, timeout_sec: float = 10.0) -> None:
        self.webhook_url = webhook_url.strip()
        self.timeout_sec = timeout_sec

    async def get_lead(self, lead_id: str) -> Lead | None:
        return None

    async def list_pending_outbound_leads(self, limit: int = 20) -> list[Lead]:
        return []

    async def update_lead(self, lead: Lead) -> None:
        if not self.webhook_url:
            return
        async with httpx.AsyncClient(timeout=self.timeout_sec) as client:
            resp = await client.post(
                self.webhook_url,
                json={"event": "lead_updated", "lead": lead.model_dump(mode="json")},
            )
            resp.raise_for_status()

    async def mark_dnd(self, lead_id: str, reason: str) -> None:
        if not self.webhook_url:
            return
        async with httpx.AsyncClient(timeout=self.timeout_sec) as client:
            resp = await client.post(
                self.webhook_url,
                json={"event": "mark_dnd", "lead_id": lead_id, "reason": reason},
            )
            resp.raise_for_status()

    async def record_site_visit(self, lead_id: str, booking: SiteVisitBooking) -> None:
        if not self.webhook_url:
            return
        async with httpx.AsyncClient(timeout=self.timeout_sec) as client:
            resp = await client.post(
                self.webhook_url,
                json={
                    "event": "record_site_visit",
                    "lead_id": lead_id,
                    "booking": booking.model_dump(mode="json"),
                },
            )
            resp.raise_for_status()

    async def record_call_row(self, row: CallSheetRow) -> None:
        if not self.webhook_url:
            return
        async with httpx.AsyncClient(timeout=self.timeout_sec) as client:
            resp = await client.post(
                self.webhook_url,
                json={"event": "call_row", "row": row.model_dump(mode="json")},
            )
            resp.raise_for_status()

    async def health_check(self) -> tuple[bool, str]:
        if not self.webhook_url:
            return False, "CRM webhook URL is not configured"
        return True, f"WebhookCRMProvider configured ({self.webhook_url})"
