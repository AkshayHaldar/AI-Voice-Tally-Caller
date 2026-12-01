"""Lead scoring rules (HOT / WARM / COLD) and timeline/budget parsers."""

from __future__ import annotations

import re
from datetime import date, datetime, timedelta, timezone
from typing import Literal

LeadScore = Literal["HOT", "WARM", "COLD"]

_IST = timezone(timedelta(hours=5, minutes=30))

_MONTH_MAP: dict[str, int] = {
    "jan": 1,
    "january": 1,
    "feb": 2,
    "february": 2,
    "mar": 3,
    "march": 3,
    "apr": 4,
    "april": 4,
    "may": 5,
    "jun": 6,
    "june": 6,
    "jul": 7,
    "july": 7,
    "aug": 8,
    "august": 8,
    "sep": 9,
    "sept": 9,
    "september": 9,
    "oct": 10,
    "october": 10,
    "nov": 11,
    "november": 11,
    "dec": 12,
    "december": 12,
}


def _today_ist() -> date:
    return datetime.now(_IST).date()


def parse_timeline_months(
    timeline_text: str | None,
    *,
    reference_date: date | None = None,
) -> int | None:
    """Parse natural Hinglish/Hindi/English timeline or calendar date into approximate months."""
    if not timeline_text:
        return None
    text = timeline_text.strip().lower()
    ref = reference_date or _today_ist()

    if any(
        kw in text
        for kw in (
            "immediate",
            "immediately",
            "ready to move",
            "rtm",
            "abhi",
            "turant",
            "jaldi",
            "this week",
            "is week",
            "this month",
            "is mahine",
            "iss mahine",
            "next month",
            "agle mahine",
        )
    ):
        return 1

    if any(kw in text for kw in ("under 3", "within 3", "less than 3", "2-3", "1-2")):
        return 2

    month_match = re.search(r"(\d+)\s*(?:month|months|mon|mahine|mahina|m)\b", text)
    if month_match:
        return int(month_match.group(1))

    year_match = re.search(r"(\d+)\s*(?:year|years|yr|yrs|saal)\b", text)
    if year_match:
        return int(year_match.group(1)) * 12

    if "next year" in text or "agle saal" in text:
        return 12

    if any(kw in text for kw in ("ek mahine", "1 mahine")):
        return 1
    if any(kw in text for kw in ("do mahine", "2 mahine")):
        return 2
    if any(kw in text for kw in ("teen mahine", "3 mahine")):
        return 3
    if any(kw in text for kw in ("chhe mahine", "6 mahine", "half year")):
        return 6

    # Parse calendar month names like "2 january", "15 jan", "february 2027", "march".
    tokens = re.findall(r"[a-z]+|\d+", text)
    for idx, tok in enumerate(tokens):
        if tok in _MONTH_MAP:
            target_month = _MONTH_MAP[tok]
            target_day = 15
            if idx > 0 and tokens[idx - 1].isdigit() and 1 <= int(tokens[idx - 1]) <= 31:
                target_day = int(tokens[idx - 1])
            elif (
                idx + 1 < len(tokens)
                and tokens[idx + 1].isdigit()
                and 1 <= int(tokens[idx + 1]) <= 31
            ):
                target_day = int(tokens[idx + 1])

            year = ref.year
            for y_tok in tokens:
                if y_tok.isdigit() and len(y_tok) == 4:
                    year = int(y_tok)
                    break
            else:
                if target_month < ref.month or (target_month == ref.month and target_day < ref.day):
                    year += 1

            safe_day = min(target_day, 28)
            target_date = date(year, target_month, safe_day)
            delta_days = max(0, (target_date - ref).days)
            return max(0, round(delta_days / 30))

    return None


def parse_budget_lakhs(budget_text: str | None) -> tuple[float | None, float | None]:
    """Parse approximate Indian real-estate budget range into `(min_lakhs, max_lakhs)`."""
    if not budget_text:
        return None, None
    text = budget_text.strip().lower().replace(",", "")

    matches = re.findall(r"(\d+(?:\.\d+)?)\s*(crore|crores|cr|lakh|lakhs|lac|lacs|l)?", text)
    values: list[float] = []
    default_is_crore = any(u in text for u in ("crore", "crores", " cr"))
    for num_str, unit in matches:
        if not num_str:
            continue
        val = float(num_str)
        if unit in {"crore", "crores", "cr"} or (not unit and default_is_crore and val < 20):
            values.append(round(val * 100, 2))
        else:
            values.append(round(val, 2))

    if not values:
        return None, None
    if len(values) == 1:
        return values[0], values[0]
    return min(values[0], values[1]), max(values[0], values[1])


def compute_lead_score(
    *,
    budget_range: str | None,
    timeline_text: str | None,
    visit_booked: bool,
    not_interested: bool,
    wrong_number: bool,
    abusive: bool,
    callback_requested: bool,
    collected_count: int,
    reference_date: date | None = None,
) -> LeadScore:
    """Score lead as HOT, WARM, or COLD based on budget, timeline (<3 months), and visit."""
    if not_interested or wrong_number or abusive:
        return "COLD"

    timeline_months = parse_timeline_months(timeline_text, reference_date=reference_date)
    has_budget = bool(budget_range and budget_range.strip())

    # HOT (budget + timeline under 3 months + visit booked)
    if has_budget and timeline_months is not None and timeline_months < 3 and visit_booked:
        return "HOT"

    if visit_booked or callback_requested or collected_count >= 2:
        if timeline_months is not None and timeline_months > 9 and not visit_booked:
            return "COLD"
        return "WARM"

    return "COLD"
