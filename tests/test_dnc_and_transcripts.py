"""Unit tests for masked transcripts and normalized DNC list enforcement."""

from __future__ import annotations

import sys
import tempfile
import unittest
from datetime import UTC, datetime
from pathlib import Path

SRC_DIR = Path(__file__).resolve().parents[1] / "src"
if str(SRC_DIR) not in sys.path:
    sys.path.insert(0, str(SRC_DIR))

from dani_voice.core.knowledge_base import KnowledgeBase
from dani_voice.core.orchestrator import TextConversationOrchestrator
from dani_voice.core.post_call import finalize_and_persist_call
from dani_voice.models.lead import Lead, LeadContact, LeadSource
from dani_voice.providers.llm.mock import MockLLMProvider
from dani_voice.storage.dnc import DNCRegistry, is_opt_out_message


class DNCAndTranscriptTests(unittest.IsolatedAsyncioTestCase):
    """Verify normalized DNC matching, automatic opt-out recording, and masked transcripts."""

    def test_dnc_normalized_matching_across_formats(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            dnc_path = Path(tmp) / "dnc.csv"
            dnc = DNCRegistry(dnc_path)
            added = dnc.add("09876543210", reason="stop calling")
            self.assertTrue(added)
            # Duplicate in different format must not re-add
            self.assertFalse(dnc.add("+91 98765-43210", reason="duplicate"))

            for variant in (
                "+919876543210",
                "+91 98765-43210",
                "919876543210",
                "09876543210",
                "9876543210",
            ):
                self.assertTrue(dnc.is_dnc(variant), f"Expected DNC match for {variant}")

            self.assertFalse(dnc.is_dnc("+919811122334"))

    def test_opt_out_phrases_do_not_false_trigger_on_home_loan_no(self) -> None:
        self.assertTrue(is_opt_out_message("Not interested, please stop calling me."))
        self.assertTrue(is_opt_out_message("Do not call again"))
        self.assertFalse(is_opt_out_message("Nahi, home loan nahi chahiye."))

    async def test_opt_out_saves_masked_transcript_and_updates_dnc(self) -> None:
        now = datetime.now(UTC)
        lead = Lead(
            lead_id="lead_opt_1",
            created_at=now,
            updated_at=now,
            contact=LeadContact(
                full_name="Suresh",
                phone_e164="+919876543210",
                phone_masked="+91-98XXXXXX10",
            ),
            source=LeadSource(channel="website"),
        )
        orch = TextConversationOrchestrator(
            llm_provider=MockLLMProvider(),
            lead=lead,
            knowledge_base=KnowledgeBase.load(),
        )
        orch.start_call()
        turn = await orch.handle_user_message("Do not call again, call me at 9876543210 never!")
        self.assertTrue(turn.ended)
        self.assertTrue(lead.compliance.dnd)

        with tempfile.TemporaryDirectory() as tmp:
            dnc = DNCRegistry(Path(tmp) / "dnc.csv")
            artifacts = await finalize_and_persist_call(
                orch,
                dnc_registry=dnc,
                logs_dir=Path(tmp) / "logs",
                transcripts_dir=Path(tmp) / "transcripts",
            )
            self.assertTrue(artifacts.dnc_added)
            self.assertTrue(dnc.is_dnc("9876543210"))

            # Filename and file content must never contain raw 10-digit number
            self.assertNotIn("9876543210", artifacts.transcript_path.name)
            self.assertIn("+91-98XXXXXX10", artifacts.transcript_path.name)
            content = artifacts.transcript_path.read_text(encoding="utf-8")
            self.assertNotIn("9876543210", content)
            self.assertIn("98XXXXXX10", content)


if __name__ == "__main__":
    unittest.main()
