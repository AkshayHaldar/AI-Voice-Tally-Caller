"""End-to-end simulation: CSV row -> call -> Sheet row (or backup) -> transcript -> alert.

Usage:
    python scripts/simulate_call.py
    python scripts/simulate_call.py --offline
    python scripts/simulate_call.py --scenario opt_out
"""

from __future__ import annotations

import argparse
import asyncio
import csv
import json
import sys
import tempfile
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import httpx

PROJECT_ROOT = Path(__file__).resolve().parents[1]
SRC_DIR = PROJECT_ROOT / "src"
if str(SRC_DIR) not in sys.path:
    sys.path.insert(0, str(SRC_DIR))

from dani_voice.core.knowledge_base import KnowledgeBase
from dani_voice.core.orchestrator import TextConversationOrchestrator
from dani_voice.core.post_call import finalize_and_persist_call
from dani_voice.importers.leads_csv import import_leads_csv
from dani_voice.models.lead import Lead, LeadContact, LeadSource
from dani_voice.providers.base import LLMResponse, NotificationEvent, Notifier, ToolCall
from dani_voice.providers.crm.google_sheets import GoogleSheetsLeadStore
from dani_voice.providers.llm.mock import MockLLMProvider
from dani_voice.providers.notifications.formatting import format_hot_lead_alert
from dani_voice.storage.dnc import DNCRegistry
from dani_voice.storage.sqlite_store import SQLiteLeadStore


class _InMemorySheetsServer:
    """Mock Google Sheets HTTP backend for offline-safe local E2E demos."""

    def __init__(self, *, offline: bool = False) -> None:
        self.offline = offline
        self.rows: list[list[str]] = []

    def make_client(self) -> httpx.AsyncClient:
        def handler(request: httpx.Request) -> httpx.Response:
            if self.offline:
                raise httpx.ConnectError("Simulated offline internet outage", request=request)
            if request.method == "GET" and ("A1:M1" in str(request.url) or "A1%3AM1" in str(request.url)):
                return httpx.Response(200, json={"values": self.rows[:1]})
            if request.method == "PUT" and ("A1:M1" in str(request.url) or "A1%3AM1" in str(request.url)):
                body = json.loads(request.content.decode("utf-8"))
                if not self.rows:
                    self.rows.extend(body.get("values", []))
                return httpx.Response(200, json={"updatedRows": 1})
            if request.method == "GET" and ("A2:M" in str(request.url) or "A2%3AM" in str(request.url)):
                return httpx.Response(200, json={"values": self.rows[1:]})
            if request.method == "POST" and ":append" in str(request.url):
                body = json.loads(request.content.decode("utf-8"))
                self.rows.extend(body.get("values", []))
                return httpx.Response(200, json={"updates": {"updatedRows": 1}})
            return httpx.Response(200, json={})

        return httpx.AsyncClient(transport=httpx.MockTransport(handler))


class _DemoAlertNotifier(Notifier):
    """Demo notifier printing the formatted email alert cleanly without needing live SMTP."""

    provider_name = "smtp_demo"

    def __init__(self, *, include_full_phone: bool = False) -> None:
        self.include_full_phone = include_full_phone
        self.sent: list[tuple[str, str]] = []

    async def notify(self, event: NotificationEvent) -> None:
        subject, body = format_hot_lead_alert(
            event,
            include_full_phone=self.include_full_phone,
        )
        self.sent.append((subject, body))

    async def health_check(self) -> tuple[bool, str]:
        return True, "Demo SMTP notifier ready"


def _load_first_clean_lead(clean_csv: Path) -> Lead:
    with clean_csv.open("r", encoding="utf-8-sig", newline="") as fh:
        rows = list(csv.DictReader(fh))
    if not rows:
        raise RuntimeError(f"No clean leads found in {clean_csv}")
    row = rows[0]
    now = datetime.now(UTC)
    phone = row["phone"]
    masked = f"+91-{phone[3:5]}XXXXXX{phone[-2:]}"
    lang = row.get("preferred_language") or "hinglish"
    if lang not in {"hi", "en", "hinglish"}:
        lang = "hinglish"
    return Lead(
        lead_id=row["lead_id"],
        created_at=now,
        updated_at=now,
        contact=LeadContact(
            full_name=row["name"],
            phone_e164=phone,
            phone_masked=masked,
            preferred_language=lang,  # type: ignore[arg-type]
        ),
        source=LeadSource(
            channel=row.get("source") or "website",
            enquiry_property=row.get("enquiry_property") or None,
            enquiry_date=row.get("enquiry_date") or None,
            consent_source=row.get("consent_source") or None,
        ),
    )


def _hot_scripted_turns() -> tuple[list[str], list[LLMResponse]]:
    user_turns = [
        "Haan boliye, main Rahul Sharma bol raha hoon.",
        "Greater Noida West Sector 1 pasand hai.",
        "Mera budget 75 lakh hai.",
        "3BHK flat dekh raha hoon.",
        "Agle mahine lena hai.",
        "Haan, home loan chahiye hoga.",
        "Is Sunday subah 11 AM ko site visit fix kar dijiye.",
    ]
    responses = [
        LLMResponse(
            reply_text="Dhanyavaad Rahul ji! Greater Noida mein aapko kaunsa location pasand hai?",
            tool_calls=[
                ToolCall(name="save_lead_field", arguments={"field": "name", "value": "Rahul Sharma"})
            ],
        ),
        LLMResponse(
            reply_text="Bahut achha. Aapne apna budget range kya socha hai?",
            tool_calls=[
                ToolCall(
                    name="save_lead_field",
                    arguments={"field": "preferred_location", "value": "Greater Noida West Sector 1"},
                )
            ],
        ),
        LLMResponse(
            reply_text="Samajh gayi. Aap 2BHK, 3BHK flat dekh rahe hain ya plot?",
            tool_calls=[
                ToolCall(name="save_lead_field", arguments={"field": "budget_range", "value": "75 lakh"})
            ],
        ),
        LLMResponse(
            reply_text="Theek hai. Aap kab tak property lene ka plan kar rahe hain?",
            tool_calls=[
                ToolCall(name="save_lead_field", arguments={"field": "property_type_bhk", "value": "3BHK flat"})
            ],
        ),
        LLMResponse(
            reply_text="Great! Kya aapko home loan ki zaroorat hogi?",
            tool_calls=[
                ToolCall(name="save_lead_field", arguments={"field": "buying_timeline", "value": "1 month"})
            ],
        ),
        LLMResponse(
            reply_text="Note kar liya hai. Site visit ke liye kaunsa din aur time slot sahi rahega?",
            tool_calls=[
                ToolCall(name="save_lead_field", arguments={"field": "home_loan_needed", "value": "yes"})
            ],
        ),
        LLMResponse(
            reply_text=(
                "Aapki site visit Sunday 11:00 AM ko confirm ho gayi hai, aur Sales Manager "
                "aapse coordinate karenge."
            ),
            tool_calls=[
                ToolCall(
                    name="book_site_visit",
                    arguments={"date": "2026-12-06", "time_slot": "11:00 AM - 12:00 PM"},
                ),
                ToolCall(name="handover_to_human", arguments={"reason": "site_visit_booked"}),
                ToolCall(name="end_call", arguments={"reason": "visit_booked"}),
            ],
        ),
    ]
    return user_turns, responses


async def run_simulation(
    *,
    csv_path: Path,
    offline: bool = False,
    scenario: str = "hot",
    work_dir: Path | None = None,
) -> dict[str, Any]:
    """Execute a complete fake call from CSV import to Sheets/backup, transcript, DNC, and alert."""
    temp_ctx = tempfile.TemporaryDirectory() if work_dir is None else None
    root = Path(temp_ctx.name) if temp_ctx is not None else work_dir
    assert root is not None

    try:
        clean_csv = root / "leads_clean.csv"
        rejected_csv = root / "rejected_leads.csv"
        dnc_csv = root / "dnc.csv"
        sqlite_db = root / "leads.db"
        backup_jsonl = root / "leads_backup.jsonl"
        transcripts_dir = root / "transcripts"
        logs_dir = root / "logs"

        summary = import_leads_csv(
            csv_path,
            clean_output_path=clean_csv,
            rejected_output_path=rejected_csv,
            dnc_csv_path=dnc_csv,
            sqlite_db_path=sqlite_db,
        )

        lead = _load_first_clean_lead(clean_csv)
        dnc = DNCRegistry(dnc_csv)
        if dnc.is_dnc(lead.contact.phone_e164):
            raise RuntimeError("Lead is on DNC list; outbound call blocked.")

        sqlite_store = SQLiteLeadStore(sqlite_db)
        sheets_server = _InMemorySheetsServer(offline=offline)

        async def _fake_token() -> str:
            return "demo-oauth-token"

        async def _no_sleep(_sec: float) -> None:
            return None

        lead_store = GoogleSheetsLeadStore(
            spreadsheet_id="demo_sheet_id",
            service_account_json_path=root / "unused_sa.json",
            backup_path=backup_jsonl,
            sqlite_store=sqlite_store,
            dnc_registry=dnc,
            max_retries=2,
            base_backoff_sec=0.0,
            http_client=sheets_server.make_client(),
            sleep_fn=_no_sleep,
            token_provider=_fake_token,
        )
        notifier = _DemoAlertNotifier(include_full_phone=False)

        if scenario == "opt_out":
            user_turns = ["Not interested, stop calling me."]
            scripted = []
        else:
            user_turns, scripted = _hot_scripted_turns()

        orch = TextConversationOrchestrator(
            llm_provider=MockLLMProvider(scripted_responses=scripted),
            lead=lead,
            knowledge_base=KnowledgeBase.load(),
            manager_name="Sales Manager",
        )
        opening = orch.start_call()
        print(f"RIYA   : {opening.reply_text}")
        for u_text in user_turns:
            print(f"CALLER : {u_text}")
            turn = await orch.handle_user_message(u_text)
            print(f"RIYA   : {turn.reply_text}")
            if turn.ended:
                break

        artifacts = await finalize_and_persist_call(
            orch,
            lead_store=lead_store,
            sqlite_store=sqlite_store,
            dnc_registry=dnc,
            notifier=notifier,
            logs_dir=logs_dir,
            transcripts_dir=transcripts_dir,
        )

        print("\nSimulation Summary")
        print("=" * 55)
        print(f"CSV Summary       : total={summary.total}, valid={summary.valid}, rejected={summary.missing_consent}")
        print(f"Offline Mode      : {offline}")
        print(f"SQLite Status     : {artifacts.local_status}")
        print(f"Lead Score        : {artifacts.call_row.lead_score}")
        print(f"Sheet Rows Written: {max(0, len(sheets_server.rows) - 1)}")
        print(f"Backup File Exists: {backup_jsonl.is_file()} ({backup_jsonl})")
        print(f"Transcript File   : {artifacts.transcript_path}")
        print(f"DNC Added         : {artifacts.dnc_added}")
        print(f"Alert Sent        : {artifacts.alert_sent}")
        if notifier.sent:
            print(f"Alert Subject     : {notifier.sent[0][0]}")

        return {
            "summary": summary,
            "artifacts": artifacts,
            "sheet_rows": sheets_server.rows,
            "backup_jsonl": backup_jsonl,
            "notifier_sent": notifier.sent,
            "dnc_csv": dnc_csv,
            "sqlite_db": sqlite_db,
        }
    finally:
        if temp_ctx is not None:
            temp_ctx.cleanup()


def main() -> int:
    parser = argparse.ArgumentParser(description="Run end-to-end simulated call demo.")
    parser.add_argument(
        "--csv",
        default=str(PROJECT_ROOT / "data" / "leads.sample.csv"),
        help="Sample Leads CSV to import and simulate.",
    )
    parser.add_argument(
        "--offline",
        action="store_true",
        help="Simulate internet off so Google Sheets fails and writes to data/leads_backup.jsonl.",
    )
    parser.add_argument(
        "--scenario",
        choices=["hot", "opt_out"],
        default="hot",
        help="Call scenario to simulate (default: hot).",
    )
    parser.add_argument(
        "--work-dir",
        default=None,
        help="Optional persistent directory for inspecting generated files (default: temp dir).",
    )
    args = parser.parse_args()
    asyncio.run(
        run_simulation(
            csv_path=Path(args.csv),
            offline=args.offline,
            scenario=args.scenario,
            work_dir=Path(args.work_dir) if args.work_dir else None,
        )
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
