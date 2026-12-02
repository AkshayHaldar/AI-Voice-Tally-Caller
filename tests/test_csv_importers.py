"""Tests for Leads/Properties CSV importers, personalized greetings, and 5 anti-hallucination checks."""

from __future__ import annotations

import csv
import json
import sys
import tempfile
import unittest
from datetime import UTC, datetime
from pathlib import Path

SRC_DIR = Path(__file__).resolve().parents[1] / "src"
if str(SRC_DIR) not in sys.path:
    sys.path.insert(0, str(SRC_DIR))

from dani_voice.core.guardrails import enforce_turn_guardrails
from dani_voice.core.knowledge_base import KnowledgeBase
from dani_voice.core.orchestrator import TextConversationOrchestrator
from dani_voice.importers.leads_csv import import_leads_csv
from dani_voice.importers.properties_csv import PropertyImportError, import_properties_csv
from dani_voice.models.lead import Lead, LeadContact, LeadSource
from dani_voice.providers.base import LLMResponse
from dani_voice.providers.llm.mock import MockLLMProvider
from dani_voice.storage.dnc import DNCRegistry
from dani_voice.storage.sqlite_store import SQLiteLeadStore


class CsvImporterAndGroundingTests(unittest.IsolatedAsyncioTestCase):
    """Verify Leads CSV, Properties CSV, personalized greeting, and zero hallucination."""

    def test_leads_csv_bom_devanagari_mapping_dnc_consent_dry_run_and_idempotency(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            mapping_path = root / "mapping.json"
            mapping_path.write_text(
                json.dumps(
                    {
                        "name": ["Full Name"],
                        "phone": ["Mobile"],
                        "source": ["Lead Source"],
                        "enquiry_property": ["Project"],
                        "enquiry_date": ["Date"],
                        "consent_source": ["Consent"],
                        "preferred_language": ["Lang"],
                    }
                ),
                encoding="utf-8",
            )

            dnc_path = root / "dnc.csv"
            DNCRegistry(dnc_path).add("9911223344", reason="opt_out")

            csv_path = root / "leads.csv"
            # Write UTF-8 with BOM + Devanagari + DNC + missing consent + duplicate + invalid
            csv_content = (
                "Full Name,Mobile,Lead Source,Project,Date,Consent,Lang\n"
                "राहुल शर्मा,+91 98765-43210,website,Dani Residency,2026-12-01,web_form,hi\n"
                "Rahul Dup,09876543210,99acres,Dani Residency,2026-12-01,portal,hinglish\n"
                "DNC User,9911223344,website,Dani Residency,2026-12-01,web_form,en\n"
                "Bad Phone,12345,website,Dani Residency,2026-12-01,web_form,en\n"
                "No Consent,9822334455,cold,Dani Residency,2026-12-01,,en\n"
            )
            csv_path.write_bytes(b"\xef\xbb\xbf" + csv_content.encode("utf-8"))

            clean_out = root / "leads_clean.csv"
            rejected_out = root / "rejected_leads.csv"
            db_path = root / "leads.db"

            # Dry run must produce summary without creating output files or DB
            dry_summary = import_leads_csv(
                csv_path,
                mapping_path=mapping_path,
                clean_output_path=clean_out,
                rejected_output_path=rejected_out,
                dnc_csv_path=dnc_path,
                sqlite_db_path=db_path,
                dry_run=True,
            )
            self.assertEqual(dry_summary.total, 5)
            self.assertEqual(dry_summary.valid, 1)
            self.assertEqual(dry_summary.duplicates, 1)
            self.assertEqual(dry_summary.invalid, 1)
            self.assertEqual(dry_summary.missing_consent, 1)
            self.assertEqual(dry_summary.on_dnc, 1)
            self.assertFalse(clean_out.exists())
            self.assertFalse(db_path.exists())

            # Real run writes clean + rejected + SQLite
            summary = import_leads_csv(
                csv_path,
                mapping_path=mapping_path,
                clean_output_path=clean_out,
                rejected_output_path=rejected_out,
                dnc_csv_path=dnc_path,
                sqlite_db_path=db_path,
                dry_run=False,
            )
            self.assertEqual(summary.valid, 1)
            self.assertEqual(summary.newly_queued_sqlite, 1)

            with clean_out.open("r", encoding="utf-8", newline="") as fh:
                clean_rows = list(csv.DictReader(fh))
            self.assertEqual(len(clean_rows), 1)
            self.assertEqual(clean_rows[0]["name"], "राहुल शर्मा")
            self.assertEqual(clean_rows[0]["phone"], "+919876543210")

            with rejected_out.open("r", encoding="utf-8", newline="") as fh:
                rejected_rows = list(csv.DictReader(fh))
            self.assertEqual(len(rejected_rows), 1)
            self.assertEqual(rejected_rows[0]["reason"], "missing_consent_source")

            # Mark lead as answered, then re-import -> must stay answered (idempotent)
            sqlite_store = SQLiteLeadStore(db_path)
            sqlite_store.update_status("+919876543210", "answered")
            reimport = import_leads_csv(
                csv_path,
                mapping_path=mapping_path,
                clean_output_path=clean_out,
                rejected_output_path=rejected_out,
                dnc_csv_path=dnc_path,
                sqlite_db_path=db_path,
            )
            self.assertEqual(reimport.newly_queued_sqlite, 0)
            self.assertEqual(reimport.already_known_sqlite, 1)
            row = sqlite_store.get_by_phone("+919876543210")
            assert row is not None
            self.assertEqual(row["status"], "answered")

    def test_personalized_greeting_uses_only_csv_name_and_enquiry_property(self) -> None:
        now = datetime.now(UTC)
        lead = Lead(
            lead_id="lead_greet_1",
            created_at=now,
            updated_at=now,
            contact=LeadContact(
                full_name="Ananya Gupta",
                phone_e164="+919876543210",
                phone_masked="+91-98XXXXXX10",
                preferred_language="hinglish",
            ),
            source=LeadSource(
                channel="website",
                enquiry_property="Dani Residency Sector 1",
                consent_source="web_form",
            ),
        )
        mock_llm = MockLLMProvider()
        orch = TextConversationOrchestrator(
            llm_provider=mock_llm,
            lead=lead,
            knowledge_base=KnowledgeBase.load(),
        )
        opening = orch.start_call()
        self.assertIn("Ananya", opening.reply_text)
        self.assertIn("Dani Residency Sector 1", opening.reply_text)
        self.assertIn("automated assistant", opening.reply_text.lower())

    def test_properties_csv_importer_validates_rows_and_writes_json(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            bad_csv = root / "bad_props.csv"
            bad_csv.write_text(
                "project_name,location,property_type,bhk,size_sqft,price_min,price_max,possession_date,amenities,status\n"
                ",Sector 1,flat,2BHK,1100,7000000,6000000,2027-01,Park,Available\n",
                encoding="utf-8",
            )
            with self.assertRaises(PropertyImportError) as ctx:
                import_properties_csv(bad_csv, output_json_path=root / "props.json")
            err_msg = str(ctx.exception)
            self.assertIn("Row 2:", err_msg)
            self.assertIn("project_name", err_msg)
            self.assertIn("price_min", err_msg)

            sample_csv = Path(__file__).resolve().parents[1] / "data" / "properties.sample.csv"
            out_json = root / "properties.json"
            projects = import_properties_csv(sample_csv, output_json_path=out_json)
            self.assertEqual(len(projects), 2)
            self.assertTrue(out_json.is_file())
            self.assertEqual(projects[0].price_min, 6500000.0)
            self.assertEqual(projects[0].price_max, 9500000.0)

    # --- 5 Tests proving agent NEVER invents prices or availability for unlisted projects ---

    def test_guardrail_1_blocks_invented_price_for_unlisted_project(self) -> None:
        kb = KnowledgeBase.load()
        facts = kb.search("Skyline Emerald Galaxy price")
        res = enforce_turn_guardrails(
            "Skyline Emerald Galaxy ka price 95 lakh hai. Kya aap visit karenge?",
            grounded_facts=facts,
            language="hinglish",
            allowed_user_text="Skyline Emerald Galaxy ka price kya hai?",
            next_question_fallback="Aapne apna budget kya socha hai?",
        )
        self.assertTrue(res.modified)
        self.assertIn("blocked_ungrounded_claim", res.reasons)
        self.assertNotIn("95 lakh", res.text)

    def test_guardrail_2_blocks_invented_unit_availability_for_unlisted_project(self) -> None:
        kb = KnowledgeBase.load()
        facts = kb.search("Horizon Towers availability")
        res = enforce_turn_guardrails(
            "Horizon Towers mein abhi 12 units available hain. Aapka naam kya hai?",
            grounded_facts=facts,
            language="en",
            allowed_user_text="Are flats available in Horizon Towers?",
            next_question_fallback="May I know your good name, please?",
        )
        self.assertTrue(res.modified)
        self.assertIn("blocked_ungrounded_claim", res.reasons)
        self.assertNotIn("12 units available", res.text)

    def test_guardrail_3_blocks_invented_rupee_symbol_and_discount_for_unlisted_project(self) -> None:
        kb = KnowledgeBase.load()
        facts = kb.search("Lotus Courtyard offer")
        res = enforce_turn_guardrails(
            "Lotus Courtyard ₹88,00,000 se start hai aur 10% discount milega.",
            grounded_facts=facts,
            language="hinglish",
            allowed_user_text="Lotus Courtyard mein kya offer hai?",
        )
        self.assertTrue(res.modified)
        self.assertIn("blocked_ungrounded_claim", res.reasons)
        self.assertNotIn("88,00,000", res.text)
        self.assertNotIn("10% discount", res.text)

    def test_guardrail_4_csv_project_with_blank_price_blocks_invented_price(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            csv_path = root / "props.csv"
            csv_path.write_text(
                "project_name,location,property_type,bhk,size_sqft,price_min,price_max,possession_date,amenities,status\n"
                "Dani Unpriced Villa,Pari Chowk,villa,4BHK,2400,,,,,Upcoming\n",
                encoding="utf-8",
            )
            json_path = root / "properties.json"
            import_properties_csv(csv_path, output_json_path=json_path)
            kb = KnowledgeBase.load(json_path)
            facts = kb.search("Dani Unpriced Villa")
            res = enforce_turn_guardrails(
                "Dani Unpriced Villa 2.5 crore ki hai.",
                grounded_facts=facts,
                language="hinglish",
                allowed_user_text="Dani Unpriced Villa ka rate kya hai?",
            )
            self.assertTrue(res.modified)
            self.assertNotIn("2.5 crore", res.text)

    async def test_guardrail_5_orchestrator_never_outputs_invented_price_or_availability(self) -> None:
        now = datetime.now(UTC)
        lead = Lead(
            lead_id="lead_unlisted_q",
            created_at=now,
            updated_at=now,
            contact=LeadContact(
                full_name="Vikas",
                phone_e164="+919876543210",
                phone_masked="+91-98XXXXXX10",
            ),
            source=LeadSource(channel="website"),
        )
        hallucinating_llm = MockLLMProvider(
            scripted_responses=[
                LLMResponse(
                    reply_text=(
                        "Apex Grandeur Sector 99 mein ₹78 lakh mein 8 flats available hain. "
                        "Aapka budget kya hai?"
                    )
                )
            ]
        )
        orch = TextConversationOrchestrator(
            llm_provider=hallucinating_llm,
            lead=lead,
            knowledge_base=KnowledgeBase.load(),
        )
        orch.start_call()
        turn = await orch.handle_user_message("Apex Grandeur Sector 99 ka price aur availability batao")
        self.assertIn("blocked_ungrounded_claim", turn.guardrail_reasons)
        self.assertNotIn("78 lakh", turn.reply_text)
        self.assertNotIn("8 flats available", turn.reply_text)
        self.assertIn("sales manager", turn.reply_text.lower())


if __name__ == "__main__":
    unittest.main()
