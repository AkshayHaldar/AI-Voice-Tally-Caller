"""Unit tests for ConversationStateMachine field order, non-repetition, and tools."""

from __future__ import annotations

import sys
import unittest
from datetime import UTC, date, datetime
from pathlib import Path

SRC_DIR = Path(__file__).resolve().parents[1] / "src"
if str(SRC_DIR) not in sys.path:
    sys.path.insert(0, str(SRC_DIR))

from dani_voice.core.prompts import QUALIFICATION_ORDER
from dani_voice.core.state_machine import ConversationStateMachine, detect_language_hint
from dani_voice.models.call import CallState
from dani_voice.models.lead import Lead, LeadContact, LeadSource


def _make_lead() -> Lead:
    now = datetime.now(UTC)
    return Lead(
        lead_id="lead_test_1",
        created_at=now,
        updated_at=now,
        contact=LeadContact(
            full_name="Lead",
            phone_e164="+919876543210",
            phone_masked="+91-98XXXXXX10",
        ),
        source=LeadSource(channel="website"),
    )


class StateMachineTests(unittest.TestCase):
    """Verify deterministic field progression and tool execution."""

    def test_qualification_order_advances_without_repeating_fields(self) -> None:
        sm = ConversationStateMachine(lead=_make_lead(), manager_name="Amit Verma")
        opening = sm.opening_message()
        self.assertIn("automated assistant", opening.lower())
        self.assertTrue(sm.disclosure_delivered)
        self.assertEqual(sm.missing_fields(), list(QUALIFICATION_ORDER))

        sm.apply_tool_call("save_lead_field", {"field": "name", "value": "Rahul Sharma"})
        self.assertEqual(sm.next_target_field(), "preferred_location")

        sm.apply_tool_call(
            "save_lead_field", {"field": "preferred_location", "value": "Greater Noida West"}
        )
        self.assertEqual(sm.next_target_field(), "budget_range")

        sm.apply_tool_call("save_lead_field", {"field": "budget_range", "value": "75 lakh"})
        sm.apply_tool_call("save_lead_field", {"field": "property_type_bhk", "value": "3BHK flat"})
        sm.apply_tool_call("save_lead_field", {"field": "buying_timeline", "value": "2 months"})
        sm.apply_tool_call("save_lead_field", {"field": "home_loan_needed", "value": "yes"})
        self.assertEqual(sm.next_target_field(), "site_visit_slot")
        self.assertEqual(sm.state, CallState.OFFER_SITE_VISIT)

        sm.apply_tool_call(
            "book_site_visit", {"date": "2026-12-06", "time_slot": "11:00 AM - 12:00 PM"}
        )
        self.assertIsNone(sm.next_target_field())
        self.assertTrue(sm.lead.site_visit.booked)
        self.assertEqual(sm.current_lead_score(), "HOT")

    def test_not_interested_sets_dnd_and_cold_score(self) -> None:
        sm = ConversationStateMachine(lead=_make_lead())
        sm.apply_tool_call("mark_not_interested", {})
        sm.apply_tool_call("end_call", {"reason": "not_interested"})
        self.assertTrue(sm.lead.compliance.dnd)
        self.assertTrue(sm.ended)
        self.assertEqual(sm.current_lead_score(), "COLD")

    def test_language_does_not_flip_on_names_or_short_slots(self) -> None:
        self.assertEqual(detect_language_hint("Akshay haldar", "hinglish"), "hinglish")
        self.assertEqual(detect_language_hint("72-89 lakhs", "hinglish"), "hinglish")
        self.assertEqual(detect_language_hint("sunday 7 pm", "hinglish"), "hinglish")
        self.assertEqual(
            detect_language_hint("Yes, I would like to speak in English please", "hinglish"),
            "en",
        )

    def test_rejects_half_info_and_evening_visit_slot_then_resolves_concrete_day(self) -> None:
        sm = ConversationStateMachine(lead=_make_lead(), reference_date=date(2026, 12, 1))
        vague_tl = sm.apply_tool_call(
            "save_lead_field", {"field": "buying_timeline", "value": "not exact date"}
        )
        self.assertFalse(vague_tl.result["ok"])
        self.assertIn("clarification_needed", vague_tl.result)
        self.assertNotIn("buying_timeline", sm.collected_fields)

        vague_visit = sm.apply_tool_call(
            "book_site_visit", {"date": "not exact date", "time_slot": "11:00 AM"}
        )
        self.assertFalse(vague_visit.result["ok"])

        dark_visit = sm.apply_tool_call(
            "book_site_visit", {"date": "sunday", "time_slot": "7:00 PM"}
        )
        self.assertFalse(dark_visit.result["ok"])
        self.assertIn("10:00 AM to 6:00 PM", dark_visit.result["clarification_needed"])

        good_visit = sm.apply_tool_call(
            "book_site_visit", {"date": "sunday", "time_slot": "11:00 AM"}
        )
        self.assertTrue(good_visit.result["ok"])
        self.assertEqual(good_visit.result["date"], "2026-12-06 (Sunday)")


if __name__ == "__main__":
    unittest.main()
