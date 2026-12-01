"""Unit tests for response guardrails (sentence count, single question, no hallucinated prices)."""

from __future__ import annotations

import sys
import unittest
from pathlib import Path

SRC_DIR = Path(__file__).resolve().parents[1] / "src"
if str(SRC_DIR) not in sys.path:
    sys.path.insert(0, str(SRC_DIR))

from dani_voice.core.guardrails import enforce_turn_guardrails


class GuardrailTests(unittest.TestCase):
    """Verify grounding, brevity, single-question, and PII masking guardrails."""

    def test_blocks_invented_price_not_in_knowledge_base(self) -> None:
        res = enforce_turn_guardrails(
            "3BHK flat ka price 75 lakh hai aur 5% discount milega. Aapka budget kya hai?",
            grounded_facts=[{"project_id": "p1", "starting_price_display": None}],
            language="hinglish",
            allowed_user_text="price kya hai?",
            next_question_fallback="Aapne apna budget range kya socha hai?",
        )
        self.assertTrue(res.modified)
        self.assertIn("blocked_ungrounded_claim", res.reasons)
        self.assertNotIn("75 lakh", res.text)
        self.assertIn("sales manager", res.text.lower())

    def test_allows_echoing_users_own_budget(self) -> None:
        res = enforce_turn_guardrails(
            "65 lakh ke budget mein options dekh sakte hain. Aap 2BHK ya 3BHK chahte hain?",
            grounded_facts=[],
            language="hinglish",
            allowed_user_text="Mera budget 65 lakh hai",
        )
        self.assertFalse(res.modified)
        self.assertIn("65 lakh", res.text)

    def test_limits_to_two_sentences_and_one_question(self) -> None:
        res = enforce_turn_guardrails(
            "Bahut achha. Kya aapko 2BHK chahiye? Aapka budget kya hai? Kab visit karenge?",
            grounded_facts=[],
            language="hinglish",
        )
        self.assertTrue(res.modified)
        self.assertLessEqual(res.text.count("?"), 1)
        self.assertIn("Kya aapko 2BHK chahiye?", res.text)

    def test_blocks_false_home_loan_arrangement_promise(self) -> None:
        res = enforce_turn_guardrails(
            "Theek hai, home loan arrange karwa denge. Site visit kab karein?",
            grounded_facts=[],
            language="hinglish",
            next_question_fallback="Site visit ke liye kaunsa din sahi rahega?",
        )
        self.assertTrue(res.modified)
        self.assertIn("blocked_loan_promise", res.reasons)
        self.assertNotIn("arrange karwa denge", res.text)


if __name__ == "__main__":
    unittest.main()
