"""Unit tests for SQLiteLeadStore per-lead status tracking and WARM digest."""

from __future__ import annotations

import sys
import tempfile
import unittest
from datetime import UTC, datetime
from pathlib import Path

SRC_DIR = Path(__file__).resolve().parents[1] / "src"
if str(SRC_DIR) not in sys.path:
    sys.path.insert(0, str(SRC_DIR))

from dani_voice.models.lead import Lead, LeadContact, LeadQualification, LeadSource
from dani_voice.storage.sqlite_store import VALID_LOCAL_STATUSES, SQLiteLeadStore


class SQLiteLeadStoreTests(unittest.TestCase):
    """Verify local SQLite status source of truth, idempotency, and WARM digest."""

    def test_status_transitions_and_validation(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            store = SQLiteLeadStore(Path(tmp) / "leads.db")
            inserted, status = store.upsert_lead_from_csv(
                lead_id="lead_9876543210",
                name="Rahul Sharma",
                phone_e164="+919876543210",
                source="website",
                enquiry_property="Dani Residency",
            )
            self.assertTrue(inserted)
            self.assertEqual(status, "pending")

            for valid_status in VALID_LOCAL_STATUSES:
                ok = store.update_status("+919876543210", valid_status)  # type: ignore[arg-type]
                self.assertTrue(ok)
                row = store.get_by_phone("9876543210")
                assert row is not None
                self.assertEqual(row["status"], valid_status)

            with self.assertRaises(ValueError):
                store.update_status("+919876543210", "invalid_status")  # type: ignore[arg-type]

    def test_reimport_preserves_existing_status_and_tracks_warm_digest(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            store = SQLiteLeadStore(Path(tmp) / "leads.db")
            store.upsert_lead_from_csv(
                lead_id="lead_9811122334",
                name="Priya",
                phone_e164="+919811122334",
                source="99acres",
            )
            now = datetime.now(UTC)
            lead = Lead(
                lead_id="lead_9811122334",
                created_at=now,
                updated_at=now,
                contact=LeadContact(
                    full_name="Priya",
                    phone_e164="+919811122334",
                    phone_masked="+91-98XXXXXX34",
                ),
                source=LeadSource(channel="99acres"),
                qualification=LeadQualification(
                    status="qualified",
                    lead_score="WARM",
                    budget_display="70 lakh",
                    preferred_locations=["Techzone 4"],
                ),
            )
            store.record_call_result(
                call_id="call_warm_1",
                lead=lead,
                status="answered",
                call_outcome="ended:WARM",
                call_duration=55.0,
                transcript_file_path="data/transcripts/warm1.txt",
                summary="Interested in Techzone 4",
            )

            # Re-importing the same phone must NOT reset status back to pending.
            inserted, status = store.upsert_lead_from_csv(
                lead_id="lead_9811122334",
                name="Priya Verma",
                phone_e164="09811122334",
                source="99acres",
            )
            self.assertFalse(inserted)
            self.assertEqual(status, "answered")

            warm = store.list_pending_warm_digest_leads()
            self.assertEqual(len(warm), 1)
            self.assertEqual(warm[0]["full_name"], "Priya Verma")

            marked = store.mark_warm_digest_sent([warm[0]["phone_e164"]])
            self.assertEqual(marked, 1)
            self.assertEqual(store.list_pending_warm_digest_leads(), [])


if __name__ == "__main__":
    unittest.main()
