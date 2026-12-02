"""Unit tests for GoogleSheetsLeadStore, exponential backoff, backup JSONL, and dedup sync."""

from __future__ import annotations

import json
import sys
import tempfile
import unittest
from pathlib import Path

import httpx

SRC_DIR = Path(__file__).resolve().parents[1] / "src"
if str(SRC_DIR) not in sys.path:
    sys.path.insert(0, str(SRC_DIR))

from dani_voice.models.lead import SHEET_HEADERS, CallSheetRow
from dani_voice.providers.crm.google_sheets import GoogleSheetsLeadStore


def _sample_row(suffix: str = "1") -> CallSheetRow:
    return CallSheetRow(
        timestamp=f"2026-12-02T14:00:0{suffix}+05:30",
        masked_phone="+91-98XXXXXX10",
        name="Rahul Sharma",
        location="Greater Noida West",
        budget="75 lakh",
        bhk_property_type="3BHK flat",
        timeline="1 month",
        loan_needed="yes",
        site_visit_slot="2026-12-06 11:00 AM",
        lead_score="HOT",
        call_duration="92.5s",
        call_outcome="visit_booked:HOT",
        transcript_file_path=f"data/transcripts/call_{suffix}.txt",
    )


class GoogleSheetsStoreTests(unittest.IsolatedAsyncioTestCase):
    """Verify Google Sheets writes, exponential backoff, offline backup, and dedup sync."""

    async def test_appends_13_columns_with_exponential_backoff_retry(self) -> None:
        sheet_values: list[list[str]] = []
        sleep_calls: list[float] = []
        append_attempts = 0

        def handler(request: httpx.Request) -> httpx.Response:
            nonlocal append_attempts
            if request.method == "GET" and ("A1:M1" in str(request.url) or "A1%3AM1" in str(request.url)):
                return httpx.Response(200, json={"values": sheet_values[:1]})
            if request.method == "PUT" and ("A1:M1" in str(request.url) or "A1%3AM1" in str(request.url)):
                body = json.loads(request.content.decode("utf-8"))
                sheet_values.extend(body["values"])
                return httpx.Response(200, json={"updatedRows": 1})
            if request.method == "GET" and ("A2:M" in str(request.url) or "A2%3AM" in str(request.url)):
                return httpx.Response(200, json={"values": sheet_values[1:]})
            if request.method == "POST" and ":append" in str(request.url):
                append_attempts += 1
                if append_attempts < 3:
                    return httpx.Response(503, text="Service unavailable")
                body = json.loads(request.content.decode("utf-8"))
                sheet_values.extend(body["values"])
                return httpx.Response(200, json={"updates": {"updatedRows": 1}})
            return httpx.Response(404)

        async def fake_sleep(sec: float) -> None:
            sleep_calls.append(sec)

        async def fake_token() -> str:
            return "test-token"

        with tempfile.TemporaryDirectory() as tmp:
            client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
            store = GoogleSheetsLeadStore(
                spreadsheet_id="sheet123",
                service_account_json_path=Path(tmp) / "sa.json",
                backup_path=Path(tmp) / "leads_backup.jsonl",
                max_retries=3,
                base_backoff_sec=0.5,
                http_client=client,
                sleep_fn=fake_sleep,
                token_provider=fake_token,
            )
            ok = await store.append_call_row(_sample_row("1"))
            self.assertTrue(ok)
            self.assertEqual(append_attempts, 3)
            self.assertEqual(sleep_calls, [0.5, 1.0])
            self.assertEqual(sheet_values[0], list(SHEET_HEADERS))
            self.assertEqual(len(sheet_values[1]), 13)
            self.assertEqual(sheet_values[1][1], "+91-98XXXXXX10")
            self.assertFalse((Path(tmp) / "leads_backup.jsonl").exists())

    async def test_falls_back_to_backup_jsonl_and_syncs_without_duplicates(self) -> None:
        online = False
        sheet_values: list[list[str]] = []

        def handler(request: httpx.Request) -> httpx.Response:
            if not online:
                raise httpx.ConnectError("Offline", request=request)
            if request.method == "GET" and ("A1:M1" in str(request.url) or "A1%3AM1" in str(request.url)):
                return httpx.Response(200, json={"values": sheet_values[:1]})
            if request.method == "PUT" and ("A1:M1" in str(request.url) or "A1%3AM1" in str(request.url)):
                body = json.loads(request.content.decode("utf-8"))
                if not sheet_values:
                    sheet_values.extend(body["values"])
                return httpx.Response(200, json={"updatedRows": 1})
            if request.method == "GET" and ("A2:M" in str(request.url) or "A2%3AM" in str(request.url)):
                return httpx.Response(200, json={"values": sheet_values[1:]})
            if request.method == "POST" and ":append" in str(request.url):
                body = json.loads(request.content.decode("utf-8"))
                sheet_values.extend(body["values"])
                return httpx.Response(200, json={"updates": {"updatedRows": 1}})
            return httpx.Response(200, json={})

        async def no_sleep(_sec: float) -> None:
            return None

        async def fake_token() -> str:
            return "test-token"

        with tempfile.TemporaryDirectory() as tmp:
            backup_path = Path(tmp) / "leads_backup.jsonl"
            client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
            store = GoogleSheetsLeadStore(
                spreadsheet_id="sheet123",
                service_account_json_path=Path(tmp) / "sa.json",
                backup_path=backup_path,
                max_retries=2,
                base_backoff_sec=0.0,
                http_client=client,
                sleep_fn=no_sleep,
                token_provider=fake_token,
            )

            row1 = _sample_row("1")
            wrote_online = await store.append_call_row(row1)
            self.assertFalse(wrote_online)
            self.assertTrue(backup_path.is_file())

            # Queuing same row twice in backup should not duplicate it.
            await store.append_call_row(row1)
            self.assertEqual(len(store.backup_queue.load_rows()), 1)

            # Now come back online, push row1 directly AND sync backup (must skip duplicate).
            online = True
            await store.append_call_row(row1)
            row2 = _sample_row("2")
            store.backup_queue.append_row(row2)

            pushed, skipped, remaining = await store.sync_backup_rows()
            self.assertEqual(pushed, 1)
            self.assertEqual(skipped, 1)
            self.assertEqual(remaining, 0)
            # Header + row1 + row2 = 3 rows total
            self.assertEqual(len(sheet_values), 3)


if __name__ == "__main__":
    unittest.main()
