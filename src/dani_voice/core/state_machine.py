"""Deterministic conversation state machine tracking qualification fields and tool actions."""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, timedelta, timezone
from typing import Any, Literal

from dani_voice.core.prompts import FIELD_QUESTIONS, QUALIFICATION_ORDER
from dani_voice.core.scoring import (
    LeadScore,
    compute_lead_score,
    parse_budget_lakhs,
    parse_timeline_months,
)
from dani_voice.models.call import CallState
from dani_voice.models.lead import Lead, SiteVisitBooking

LanguageCode = Literal["hi", "en", "hinglish"]

_IST = timezone(timedelta(hours=5, minutes=30))
_DEVANAGARI_RE = re.compile(r"[\u0900-\u097F]")
_HINGLISH_MARKERS = {
    "haan",
    "han",
    "ha",
    "nahi",
    "nhi",
    "kya",
    "hai",
    "hain",
    "ho",
    "hoon",
    "chahiye",
    "chaiye",
    "mera",
    "meri",
    "mere",
    "aap",
    "aapka",
    "kar",
    "karo",
    "batao",
    "bataiye",
    "baat",
    "samay",
    "mein",
    "me",
    "lakh",
    "lakhs",
    "crore",
    "ji",
    "theek",
    "thik",
    "abhi",
    "baad",
    "kal",
    "parso",
    "ghar",
    "flat",
    "plot",
    "dekh",
    "raha",
    "rahi",
    "lena",
    "lenge",
}
_ENGLISH_STRUCTURE_WORDS = {
    "i",
    "im",
    "i'm",
    "my",
    "we",
    "you",
    "your",
    "am",
    "is",
    "are",
    "was",
    "want",
    "need",
    "looking",
    "prefer",
    "please",
    "thank",
    "thanks",
    "would",
    "could",
    "can",
    "what",
    "which",
    "where",
    "when",
    "how",
    "english",
    "speak",
    "schedule",
    "visit",
}
_ABUSIVE_PATTERNS = (
    "fuck",
    "bitch",
    "asshole",
    "bastard",
    "idiot",
    "stupid",
    "shut up",
    "chutiya",
    "madarchod",
    "behenchod",
    "bhosdike",
    "gaali",
    "harami",
    "kamina",
    "bakwas band",
)
_VAGUE_MARKERS = (
    "not exact",
    "not sure",
    "maybe",
    "depends",
    "sometime",
    "anytime",
    "any time",
    "pata nahi",
    "maloom nahi",
    "confirm nahi",
    "baad mein dekh",
    "let you know",
    "tbd",
    "unknown",
)
_WEEKDAYS = {
    "monday": 0,
    "mon": 0,
    "tuesday": 1,
    "tue": 1,
    "wednesday": 2,
    "wed": 2,
    "thursday": 3,
    "thu": 3,
    "friday": 4,
    "fri": 4,
    "saturday": 5,
    "sat": 5,
    "sunday": 6,
    "sun": 6,
}


@dataclass
class ExecutedToolCall:
    """Record of one tool call executed against the state machine."""

    name: str
    arguments: dict[str, Any]
    result: dict[str, Any]


def detect_language_hint(text: str, current: LanguageCode = "hinglish") -> LanguageCode:
    """Detect caller language without letting short names/numbers flip Hinglish to English."""
    stripped = text.strip()
    if not stripped:
        return current
    if _DEVANAGARI_RE.search(stripped):
        return "hi"

    words = set(re.findall(r"[a-zA-Z']+", stripped.lower()))
    if words & _HINGLISH_MARKERS:
        return "hinglish"

    if "english" in words:
        return "en"

    # Require clear conversational English structure (>= 3 words and an English function/verb word)
    # so short slot answers like "Akshay Haldar", "72-89 lakhs", or "sunday 7 pm" keep current lang.
    if len(words) >= 3 and (words & _ENGLISH_STRUCTURE_WORDS):
        return "en"

    return current


def is_abusive_message(text: str) -> bool:
    """Check if caller text contains explicit hostile or abusive language."""
    lowered = text.lower()
    return any(term in lowered for term in _ABUSIVE_PATTERNS)


def _normalize_yes_no(value: str) -> bool | None:
    lowered = value.strip().lower()
    if any(
        tok in lowered for tok in ("yes", "haan", "han", "ha", "true", "need", "chahiye", "zaroorat")
    ):
        return True
    if any(tok in lowered for tok in ("no", "nahi", "nhi", "false", "cash", "self", "not needed")):
        return False
    return None


def _is_vague_value(value: str) -> bool:
    lowered = value.strip().lower()
    return any(marker in lowered for marker in _VAGUE_MARKERS)


def _resolve_visit_date(raw_date: str, *, reference_date: date | None = None) -> str | None:
    """Resolve relative days (`tomorrow`, `Sunday`, `next Sunday`) into a concrete ISO date."""
    cleaned = raw_date.strip()
    lowered = cleaned.lower()
    if not cleaned or _is_vague_value(cleaned) or lowered in {"weekend", "this weekend", "next week"}:
        return None

    ref = reference_date or datetime.now(_IST).date()

    if any(w in lowered for w in ("today", "aaj")):
        return f"{ref.isoformat()} ({ref.strftime('%A')})"
    if any(w in lowered for w in ("tomorrow", "kal")):
        target = ref + timedelta(days=1)
        return f"{target.isoformat()} ({target.strftime('%A')})"
    if "parso" in lowered:
        target = ref + timedelta(days=2)
        return f"{target.isoformat()} ({target.strftime('%A')})"

    for day_name, weekday_idx in _WEEKDAYS.items():
        if re.search(rf"\b{day_name}\b", lowered):
            days_ahead = (weekday_idx - ref.weekday()) % 7
            if days_ahead == 0:
                days_ahead = 7
            target = ref + timedelta(days=days_ahead)
            return f"{target.isoformat()} ({target.strftime('%A')})"

    # If a numeric date or month name is present, accept it as concrete.
    if re.search(r"\d", cleaned):
        return cleaned

    return None


def _parse_hour_24(time_slot: str) -> int | None:
    """Extract 24-hour start hour from strings like `7:00 PM`, `11 AM`, `14:30`."""
    lowered = time_slot.strip().lower()
    match = re.search(r"\b(\d{1,2})(?::(\d{2}))?\s*(am|pm)?\b", lowered)
    if not match:
        return None
    hour = int(match.group(1))
    meridiem = match.group(3)
    if meridiem == "pm" and hour < 12:
        hour += 12
    elif meridiem == "am" and hour == 12:
        hour = 0
    return hour


@dataclass
class ConversationStateMachine:
    """Tracks collected qualification slots, call state, tool actions, and lead scoring."""

    lead: Lead
    manager_name: str = "Sales Manager"
    reference_date: date | None = None
    state: CallState = CallState.INIT
    language: LanguageCode = "hinglish"
    disclosure_delivered: bool = False
    permission_granted: bool = False
    collected_fields: dict[str, str] = field(default_factory=dict)
    clarified_fields: set[str] = field(default_factory=set)
    callback_time: str | None = None
    not_interested: bool = False
    wrong_number: bool = False
    abusive: bool = False
    handover_reason: str | None = None
    end_reason: str | None = None
    ended: bool = False
    turn_count: int = 0

    def opening_message(self) -> str:
        """Build Riya's mandatory opening greeting, AI disclosure, and 2-min permission ask.

        Uses only verified CSV/lead facts (`name` and `enquiry_property`) when available.
        """
        self.state = CallState.GREETING_AND_DISCLOSURE
        self.disclosure_delivered = True
        pref = self.lead.contact.preferred_language
        self.language = pref if pref in {"hi", "en", "hinglish"} else "hinglish"

        raw_name = (self.lead.contact.full_name or "").strip()
        first_name = ""
        if raw_name and raw_name.lower() not in {"lead", "unknown", "caller"}:
            first_name = raw_name.split()[0]

        enquiry_prop = (self.lead.source.enquiry_property or "").strip()

        if self.language == "en":
            greet = f"Hello {first_name}!" if first_name else "Hello!"
            about = (
                f"your enquiry for {enquiry_prop}"
                if enquiry_prop
                else "your property enquiry"
            )
            return (
                f"{greet} I am Riya, an automated assistant calling from Dani Enterprises. "
                f"May I take two minutes to speak with you about {about}?"
            )

        if self.language == "hi":
            greet = f"नमस्ते {first_name} जी!" if first_name else "नमस्ते!"
            about = (
                f"{enquiry_prop} प्रॉपर्टी की जानकारी"
                if enquiry_prop
                else "आपकी प्रॉपर्टी की जानकारी"
            )
            return (
                f"{greet} मैं रिया हूँ, Dani Enterprises से automated assistant। "
                f"क्या {about} पर दो मिनट बात हो सकती है?"
            )

        greet = f"Namaste {first_name} ji!" if first_name else "Namaste!"
        about = (
            f"aapki {enquiry_prop} property enquiry"
            if enquiry_prop
            else "aapki property enquiry"
        )
        return (
            f"{greet} Main Riya hoon, Dani Enterprises se automated assistant. "
            f"Kya {about} par do minute baat ho sakti hai?"
        )

    def missing_fields(self) -> list[str]:
        """Return uncollected qualification fields in the required collection order."""
        return [f for f in QUALIFICATION_ORDER if not self.collected_fields.get(f)]

    def next_target_field(self) -> str | None:
        """Return the single next field to ask for, or None if all 7 are collected."""
        missing = self.missing_fields()
        return missing[0] if missing else None

    def next_question_text(self) -> str:
        """Return a short, localized fallback question for the next uncollected field."""
        target = self.next_target_field()
        if target is None:
            visit_slot = self.collected_fields.get("site_visit_slot", "")
            if self.language == "en":
                return (
                    f"Your visit for {visit_slot} is noted, and {self.manager_name} from "
                    "Dani Enterprises will coordinate with you."
                )
            if self.language == "hi":
                return (
                    f"आपकी विज़िट ({visit_slot}) नोट कर ली गई है और Dani Enterprises से "
                    f"{self.manager_name} आपसे संपर्क करेंगे।"
                )
            return (
                f"Aapki site visit ({visit_slot}) confirm ho gayi hai, aur Dani Enterprises se "
                f"{self.manager_name} aapse coordinate karenge."
            )

        q_map = FIELD_QUESTIONS[target]
        return q_map.get(self.language, q_map["hinglish"])

    def update_from_user_text(self, user_text: str) -> None:
        """Update language mirror and turn state from caller input before calling the LLM."""
        self.turn_count += 1
        self.language = detect_language_hint(user_text, self.language)
        if not self.permission_granted and self.state == CallState.GREETING_AND_DISCLOSURE:
            lowered = user_text.strip().lower()
            if any(
                ok in lowered
                for ok in ("haan", "han", "yes", "ok", "okay", "sure", "boliye", "bataiye", "ji")
            ):
                self.permission_granted = True
                self.state = CallState.QUALIFY_REQUIREMENT

    def build_state_instruction(self) -> str:
        """Construct deterministic guidance telling the LLM which field is collected vs next."""
        collected_summary = (
            ", ".join(f"{k}={v}" for k, v in self.collected_fields.items()) or "none yet"
        )
        next_field = self.next_target_field()
        next_q = self.next_question_text()

        if self.ended:
            return (
                f"Call has ended (reason={self.end_reason}). "
                "Give a brief 1-sentence polite closing only."
            )

        if self.state == CallState.GREETING_AND_DISCLOSURE and not self.permission_granted:
            return (
                f"Active language to mirror: {self.language}. "
                f"Already collected fields (DO NOT ask again): {collected_summary}. "
                "You are waiting for caller's permission to speak for 2 minutes, OR if they already "
                "shared details/intent, save them with save_lead_field and ask only the next missing "
                f"field ({next_field}): '{next_q}'. If they ask 'who are you?', clarify you are Riya, "
                "automated assistant from Dani Enterprises Greater Noida."
            )

        if next_field is None:
            return (
                f"Active language to mirror: {self.language}. "
                f"All qualification fields are collected: {collected_summary}. "
                "If visit is booked, repeat back the booked date & time, mention manager "
                f"{self.manager_name}, call handover_to_human(reason='site_visit_booked') and "
                "end_call(reason='visit_booked'). Keep reply <= 2 short sentences."
            )

        return (
            f"Active language to mirror: {self.language}. "
            f"Already collected fields (DO NOT repeat these questions): {collected_summary}. "
            f"Next single field to collect right now: '{next_field}'. "
            f"Ask only about '{next_field}' (example phrasing: '{next_q}'). "
            "If the caller's latest message gives vague/half info (e.g., not exact date, undecided, "
            "or site visit after 6 PM), politely ask 1 short clarifying question instead of guessing. "
            "Otherwise save via save_lead_field (or book_site_visit for concrete 10 AM-6 PM slots). "
            "Maximum 2 short sentences, at most 1 question."
        )

    def apply_tool_call(self, name: str, arguments: dict[str, Any]) -> ExecutedToolCall:
        """Execute one tool call deterministically and refresh lead state & score."""
        result: dict[str, Any]

        if name == "save_lead_field":
            field_name = str(arguments.get("field", "")).strip()
            value = str(arguments.get("value", "")).strip()
            result = self._handle_save_lead_field(field_name, value)
        elif name == "book_site_visit":
            visit_date = str(arguments.get("date", "")).strip()
            time_slot = str(arguments.get("time_slot", "")).strip()
            result = self._handle_book_site_visit(visit_date, time_slot)
        elif name == "request_callback":
            cb_time = str(arguments.get("time", "")).strip() or "later"
            self.callback_time = cb_time
            self.state = CallState.CALLBACK_SCHEDULED
            self.lead.qualification.status = "callback"
            self.lead.qualification.notes = (
                f"{self.lead.qualification.notes or ''} Callback requested: {cb_time}".strip()
            )
            result = {"ok": True, "callback_time": cb_time}
        elif name == "mark_not_interested":
            self.not_interested = True
            self.state = CallState.OPT_OUT_DND
            self.lead.compliance.dnd = True
            self.lead.compliance.dnd_reason = "caller_not_interested"
            self.lead.compliance.dnd_updated_at = datetime.now(UTC)
            self.lead.qualification.status = "not_interested"
            result = {"ok": True, "dnd": True}
        elif name == "handover_to_human":
            reason = str(arguments.get("reason", "human_requested")).strip() or "human_requested"
            self.handover_reason = reason
            self.lead.qualification.notes = (
                f"{self.lead.qualification.notes or ''} Handover: {reason}".strip()
            )
            result = {"ok": True, "manager": self.manager_name, "reason": reason}
        elif name == "end_call":
            reason = str(arguments.get("reason", "completed")).strip() or "completed"
            self.end_reason = reason
            if reason == "wrong_number":
                self.wrong_number = True
                self.not_interested = True
                self.lead.compliance.dnd = True
                self.lead.compliance.dnd_reason = "wrong_number"
                self.lead.qualification.status = "not_interested"
            elif reason == "abusive_caller":
                self.abusive = True
            self.ended = True
            self.state = CallState.ENDED
            result = {"ok": True, "ended": True, "reason": reason}
        else:
            result = {"ok": False, "error": f"Unknown tool: {name}"}

        self._refresh_score_and_timestamps()
        return ExecutedToolCall(name=name, arguments=arguments, result=result)

    def _handle_save_lead_field(self, field_name: str, value: str) -> dict[str, Any]:
        aliases = {
            "location": "preferred_location",
            "budget": "budget_range",
            "bhk": "property_type_bhk",
            "property_type": "property_type_bhk",
            "timeline": "buying_timeline",
            "home_loan": "home_loan_needed",
            "loan": "home_loan_needed",
        }
        canonical = aliases.get(field_name, field_name)
        if canonical not in QUALIFICATION_ORDER:
            return {"ok": False, "error": f"Unsupported field '{field_name}'"}
        if not value:
            return {"ok": False, "error": "Empty value"}

        self.permission_granted = True

        # Handle half-information / vague budget or timeline once before accepting undecided.
        if canonical == "budget_range":
            b_min, b_max = parse_budget_lakhs(value)
            if (b_min is None or _is_vague_value(value)) and canonical not in self.clarified_fields:
                self.clarified_fields.add(canonical)
                return {
                    "ok": False,
                    "clarification_needed": (
                        "Budget is vague/unclear. Ask once for an approximate range (e.g., 60-80 lakh)."
                    ),
                }
            self.lead.qualification.budget_display = value
            self.lead.qualification.budget_min_lakhs = b_min
            self.lead.qualification.budget_max_lakhs = b_max

        elif canonical == "buying_timeline":
            months = parse_timeline_months(value, reference_date=self.reference_date)
            if (months is None or _is_vague_value(value)) and canonical not in self.clarified_fields:
                self.clarified_fields.add(canonical)
                return {
                    "ok": False,
                    "clarification_needed": (
                        "Timeline is vague/not exact. Ask once for an approximate timeframe "
                        "(e.g., 1-2 months, 3-6 months, or later)."
                    ),
                }
            self.lead.qualification.timeline_display = value
            self.lead.qualification.timeline_months = months

        self.collected_fields[canonical] = value
        self.state = CallState.QUALIFY_REQUIREMENT

        if canonical == "name":
            self.lead.contact.full_name = value
        elif canonical == "preferred_location":
            if value not in self.lead.qualification.preferred_locations:
                self.lead.qualification.preferred_locations.append(value)
        elif canonical == "property_type_bhk":
            self.lead.qualification.property_type_bhk = value
            lowered = value.lower()
            property_type_map: dict[str, Literal["flat", "plot", "villa", "commercial"]] = {
                "flat": "flat",
                "plot": "plot",
                "villa": "villa",
                "commercial": "commercial",
            }
            for keyword, mapped_type in property_type_map.items():
                if keyword in lowered or ("bhk" in lowered and keyword == "flat"):
                    self.lead.qualification.property_type = mapped_type
                    break
            bhk_match = re.search(r"(\d\s*bhk)", lowered)
            if bhk_match:
                self.lead.qualification.configuration = bhk_match.group(1).replace(" ", "").upper()
        elif canonical == "home_loan_needed":
            self.lead.qualification.home_loan_needed = _normalize_yes_no(value)

        if self.lead.qualification.status == "new":
            self.lead.qualification.status = "contacted"
        if len(self.collected_fields) >= 4 and not self.lead.site_visit.booked:
            self.lead.qualification.status = "qualified"
        if self.next_target_field() == "site_visit_slot":
            self.state = CallState.OFFER_SITE_VISIT

        return {
            "ok": True,
            "field": canonical,
            "value": value,
            "next_field": self.next_target_field(),
        }

    def _handle_book_site_visit(self, visit_date: str, time_slot: str) -> dict[str, Any]:
        if not visit_date or not time_slot:
            return {"ok": False, "error": "Both date and time_slot are required"}

        resolved_date = _resolve_visit_date(visit_date, reference_date=self.reference_date)
        if resolved_date is None:
            return {
                "ok": False,
                "clarification_needed": (
                    "Visit date is vague or incomplete. Ask the caller for a specific day or date "
                    "(e.g., this Saturday or 6 December)."
                ),
            }

        hour_24 = _parse_hour_24(time_slot)
        if _is_vague_value(time_slot) or hour_24 is None or hour_24 < 10 or hour_24 > 18:
            return {
                "ok": False,
                "clarification_needed": (
                    "Site visits are only conducted during daylight hours (10:00 AM to 6:00 PM). "
                    "Politely explain this and ask for a daytime slot."
                ),
            }

        self.permission_granted = True
        self.collected_fields["site_visit_slot"] = f"{resolved_date} ({time_slot})"
        self.state = CallState.CONFIRM_SITE_VISIT
        self.lead.qualification.status = "visit_booked"
        self.lead.site_visit = SiteVisitBooking(
            booked=True,
            project_id=self.lead.source.enquiry_project_id,
            preferred_date=resolved_date,
            preferred_time_window=time_slot,
            assigned_manager=self.manager_name,
            confirmation_sent=False,
        )
        return {
            "ok": True,
            "booked": True,
            "date": resolved_date,
            "time_slot": time_slot,
            "manager": self.manager_name,
        }

    def _refresh_score_and_timestamps(self) -> None:
        self.lead.updated_at = datetime.now(UTC)
        self.lead.qualification.lead_score = self.current_lead_score()

    def current_lead_score(self) -> LeadScore:
        """Compute current HOT / WARM / COLD score from state machine fields."""
        return compute_lead_score(
            budget_range=self.collected_fields.get("budget_range"),
            timeline_text=self.collected_fields.get("buying_timeline"),
            visit_booked=self.lead.site_visit.booked,
            not_interested=self.not_interested,
            wrong_number=self.wrong_number,
            abusive=self.abusive,
            callback_requested=self.callback_time is not None,
            collected_count=len(self.collected_fields),
            reference_date=self.reference_date,
        )
