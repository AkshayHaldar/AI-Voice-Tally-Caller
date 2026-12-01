"""Unit tests for lead scoring (HOT / WARM / COLD) and Indian timeline/budget parsing."""

from __future__ import annotations

import sys
import unittest
from datetime import date
from pathlib import Path

SRC_DIR = Path(__file__).resolve().parents[1] / "src"
if str(SRC_DIR) not in sys.path:
    sys.path.insert(0, str(SRC_DIR))

from dani_voice.core.scoring import (
    compute_lead_score,
    parse_budget_lakhs,
    parse_timeline_months,
)


class ScoringTests(unittest.TestCase):
    """Verify HOT, WARM, and COLD lead scoring rules."""

    def test_hot_requires_budget_timeline_under_3_months_and_visit_booked(self) -> None:
        score = compute_lead_score(
            budget_range="70-85 lakh",
            timeline_text="2 months",
            visit_booked=True,
            not_interested=False,
            wrong_number=False,
            abusive=False,
            callback_requested=False,
            collected_count=7,
        )
        self.assertEqual(score, "HOT")

    def test_warm_when_timeline_is_6_months_even_with_visit(self) -> None:
        score = compute_lead_score(
            budget_range="70 lakh",
            timeline_text="6 months",
            visit_booked=True,
            not_interested=False,
            wrong_number=False,
            abusive=False,
            callback_requested=False,
            collected_count=6,
        )
        self.assertEqual(score, "WARM")

    def test_cold_when_not_interested_or_wrong_number(self) -> None:
        self.assertEqual(
            compute_lead_score(
                budget_range="80 lakh",
                timeline_text="1 month",
                visit_booked=True,
                not_interested=True,
                wrong_number=False,
                abusive=False,
                callback_requested=False,
                collected_count=4,
            ),
            "COLD",
        )

    def test_parsers_handle_indian_formats_and_calendar_dates(self) -> None:
        ref = date(2026, 12, 1)
        self.assertEqual(parse_timeline_months("immediate", reference_date=ref), 1)
        self.assertEqual(parse_timeline_months("do mahine mein", reference_date=ref), 2)
        self.assertEqual(parse_timeline_months("2 january", reference_date=ref), 1)
        self.assertEqual(parse_timeline_months("15 march", reference_date=ref), 3)
        self.assertEqual(parse_timeline_months("1 year", reference_date=ref), 12)
        self.assertEqual(parse_budget_lakhs("70 to 90 lakh"), (70.0, 90.0))
        self.assertEqual(parse_budget_lakhs("1.2 cr"), (120.0, 120.0))

    def test_hot_with_calendar_date_within_3_months(self) -> None:
        score = compute_lead_score(
            budget_range="72-89 lakhs",
            timeline_text="2 january",
            visit_booked=True,
            not_interested=False,
            wrong_number=False,
            abusive=False,
            callback_requested=False,
            collected_count=7,
            reference_date=date(2026, 12, 1),
        )
        self.assertEqual(score, "HOT")


if __name__ == "__main__":
    unittest.main()
