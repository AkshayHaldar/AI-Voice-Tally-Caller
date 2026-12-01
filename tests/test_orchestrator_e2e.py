"""End-to-end tests for TextConversationOrchestrator, tool calling, and Gemini formatting."""

from __future__ import annotations

import json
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
from dani_voice.models.call import ChatMessage
from dani_voice.models.lead import Lead, LeadContact, LeadSource
from dani_voice.providers.base import LLMResponse, ToolCall
from dani_voice.providers.llm.gemini import GeminiLLMProvider
from dani_voice.providers.llm.mock import MockLLMProvider


def _make_lead() -> Lead:
    now = datetime.now(UTC)
    return Lead(
        lead_id="lead_e2e_1",
        created_at=now,
        updated_at=now,
        contact=LeadContact(
            full_name="Lead",
            phone_e164="+919876543210",
            phone_masked="+91-98XXXXXX10",
        ),
        source=LeadSource(channel="website", enquiry_project_id="dani_gn_west_sector1"),
    )


class OrchestratorE2ETests(unittest.IsolatedAsyncioTestCase):
    """Verify multi-turn tool execution, two-round tool responses, and safety cutoffs."""

    async def test_two_round_tool_call_and_audit_log(self) -> None:
        scripted = [
            # Round 1: model emits only functionCall without text
            LLMResponse(
                reply_text="",
                tool_calls=[
                    ToolCall(
                        name="save_lead_field",
                        arguments={"field": "name", "value": "Vikram"},
                        thought_signature="sig_1",
                    )
                ],
                latency_ms=120.0,
                estimated_cost_usd=0.0002,
            ),
            # Round 2: model receives functionResponse and speaks next question
            LLMResponse(
                reply_text="Dhanyavaad Vikram ji! Greater Noida mein aapko kaunsa location pasand hai?",
                latency_ms=110.0,
                estimated_cost_usd=0.0002,
            ),
        ]
        mock_llm = MockLLMProvider(scripted_responses=scripted)
        orch = TextConversationOrchestrator(
            llm_provider=mock_llm,
            lead=_make_lead(),
            knowledge_base=KnowledgeBase.load(),
            manager_name="Amit Verma",
        )
        opening = orch.start_call()
        self.assertIn("automated assistant", opening.reply_text.lower())

        turn = await orch.handle_user_message("Haan boliye, mera naam Vikram hai.")
        self.assertEqual(turn.tool_calls[0].name, "save_lead_field")
        self.assertEqual(orch.state_machine.collected_fields["name"], "Vikram")
        self.assertIn("location", turn.reply_text.lower())
        # Second LLM request must already know `name` is collected and target `preferred_location`
        self.assertEqual(mock_llm.requests[1].lead_context["next_field"], "preferred_location")

        with tempfile.TemporaryDirectory() as tmp:
            log_path = orch.finalize_call(logs_dir=tmp)
            raw = log_path.read_text(encoding="utf-8")
            self.assertNotIn("9876543210", raw)
            payload = json.loads(raw.strip())
            self.assertTrue(payload["disclosure_delivered"])
            self.assertGreaterEqual(len(payload["turns"]), 3)

    async def test_abusive_caller_ends_call_immediately_without_calling_llm(self) -> None:
        mock_llm = MockLLMProvider()
        orch = TextConversationOrchestrator(
            llm_provider=mock_llm,
            lead=_make_lead(),
            knowledge_base=KnowledgeBase.load(),
        )
        orch.start_call()
        turn = await orch.handle_user_message("Shut up idiot")
        self.assertTrue(turn.ended)
        self.assertEqual(turn.lead_score, "COLD")
        self.assertEqual(len(mock_llm.requests), 0)

    def test_gemini_build_contents_starts_with_user_and_maps_function_role(self) -> None:
        history = [
            ChatMessage(role="assistant", content="Namaste!"),
            ChatMessage(role="user", content="Haan boliye"),
            ChatMessage(
                role="assistant",
                content="",
                tool_calls=[
                    {
                        "name": "save_lead_field",
                        "arguments": {"field": "name", "value": "Aman"},
                        "thought_signature": "abc",
                    }
                ],
            ),
            ChatMessage(
                role="tool",
                tool_name="save_lead_field",
                tool_response={"ok": True},
            ),
        ]
        contents = GeminiLLMProvider._build_contents(history)
        self.assertEqual(contents[0]["role"], "user")
        self.assertEqual(contents[-2]["parts"][0]["thoughtSignature"], "abc")
        self.assertEqual(contents[-1]["role"], "user")
        self.assertIn("functionResponse", contents[-1]["parts"][0])


if __name__ == "__main__":
    unittest.main()
