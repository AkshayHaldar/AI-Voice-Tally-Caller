"""Response guardrails enforcing brevity, single-question turns, and factual grounding."""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any

from dani_voice.utils.masking import scrub_phones_in_text

_SENTENCE_SPLIT_RE = re.compile(r"(?<=[.!?।])\s+")
_PRICE_CLAIM_RE = re.compile(
    r"(?:₹\s*\d[\d,\.]*|\brs\.?\s*\d[\d,\.]*|\binr\s*\d[\d,\.]*|"
    r"\b\d+(?:\.\d+)?\s*(?:lakh|lakhs|lac|lacs|crore|crores|cr)\b|"
    r"\b\d+(?:\.\d+)?\s*%\s*(?:discount|off|roi|return|interest)\b|"
    r"\brera\s*(?:no|number|id|#|:)?\s*[a-z0-9\-/]{4,}|"
    r"\b\d+\s+(?:units?|flats?|plots?|villas?)\s+(?:available|left|remaining)\b|"
    r"\bonly\s+\d+\s+(?:units?|flats?|plots?|villas?|left)\b)",
    re.IGNORECASE,
)
_LOAN_PROMISE_RE = re.compile(
    r"\b(?:home\s+)?loan\s+(?:arrange|approve|sanction|guarantee|pakka)\s*(?:karwa|ho\s*jayega|denge)?",
    re.IGNORECASE,
)

SAFE_PRICING_FALLBACK = {
    "hinglish": "Exact pricing aur availability details hamare sales manager aapke saath share karenge.",
    "hi": "सही कीमत और उपलब्धता की जानकारी हमारे सेल्स मैनेजर आपके साथ साझा करेंगे।",
    "en": "Our sales manager will share the exact pricing and availability details with you.",
}
SAFE_LOAN_FALLBACK = {
    "hinglish": "Home loan requirement note kar li hai, hamare sales manager bank options mein help karenge.",
    "hi": "होम लोन की आवश्यकता नोट कर ली गई है, हमारे सेल्स मैनेजर बैंक विकल्पों में मदद करेंगे।",
    "en": "I have noted your home loan requirement, and our sales manager can help with bank options.",
}


@dataclass
class GuardrailResult:
    """Outcome of applying voice and grounding guardrails to an agent reply."""

    text: str
    modified: bool = False
    reasons: list[str] = field(default_factory=list)


def _split_sentences(text: str) -> list[str]:
    cleaned = re.sub(r"\s+", " ", text).strip()
    if not cleaned:
        return []
    parts = [p.strip() for p in _SENTENCE_SPLIT_RE.split(cleaned) if p.strip()]
    return parts


def _collect_allowed_claims(
    grounded_facts: list[dict[str, Any]],
    allowed_user_text: str,
) -> str:
    pieces: list[str] = [allowed_user_text.lower()]
    for fact in grounded_facts:
        for key in (
            "starting_price_display",
            "rera_number",
            "possession_status",
            "status",
            "size_sqft",
            "highlights",
            "amenities",
        ):
            val = fact.get(key)
            if isinstance(val, str):
                pieces.append(val.lower())
            elif isinstance(val, list):
                pieces.extend(str(item).lower() for item in val)
    return " ".join(pieces)


def enforce_turn_guardrails(
    reply_text: str,
    *,
    grounded_facts: list[dict[str, Any]],
    language: str = "hinglish",
    allowed_user_text: str = "",
    next_question_fallback: str = "",
) -> GuardrailResult:
    """Enforce no-hallucination claims, max 2 short sentences, max 1 question, and PII masking."""
    reasons: list[str] = []
    modified = False

    text = scrub_phones_in_text(reply_text.strip())
    if text != reply_text.strip():
        modified = True
        reasons.append("masked_phone_pii")

    # 1. Grounding check: block invented prices, discounts, percentages, or RERA numbers.
    allowed_blob = _collect_allowed_claims(grounded_facts, allowed_user_text)
    for match in _PRICE_CLAIM_RE.finditer(text):
        claim = match.group(0).strip().lower()
        if claim not in allowed_blob:
            lang_key = language if language in SAFE_PRICING_FALLBACK else "hinglish"
            fallback_msg = SAFE_PRICING_FALLBACK[lang_key]
            text = f"{fallback_msg} {next_question_fallback}".strip()
            modified = True
            reasons.append("blocked_ungrounded_claim")
            break

    # 1b. Block binding promises on home loan approval/arrangement.
    if _LOAN_PROMISE_RE.search(text):
        lang_key = language if language in SAFE_LOAN_FALLBACK else "hinglish"
        loan_msg = SAFE_LOAN_FALLBACK[lang_key]
        text = f"{loan_msg} {next_question_fallback}".strip()
        modified = True
        reasons.append("blocked_loan_promise")

    # 2. Enforce at most 2 sentences.
    sentences = _split_sentences(text)
    if len(sentences) > 2:
        sentences = sentences[:2]
        modified = True
        reasons.append("trimmed_to_two_sentences")

    # 3. Enforce at most 1 question per turn.
    question_seen = False
    filtered_sentences: list[str] = []
    for sentence in sentences:
        if "?" in sentence:
            if not question_seen:
                first_q = sentence.split("?", 1)[0].strip() + "?"
                filtered_sentences.append(first_q)
                question_seen = True
                if first_q != sentence:
                    modified = True
                    reasons.append("trimmed_extra_question")
            else:
                modified = True
                reasons.append("dropped_second_question")
        else:
            filtered_sentences.append(sentence)

    final_text = " ".join(filtered_sentences).strip()
    if not final_text:
        final_text = next_question_fallback or SAFE_PRICING_FALLBACK["hinglish"]
        modified = True
        reasons.append("empty_fallback")

    return GuardrailResult(text=final_text, modified=modified, reasons=reasons)
