"""Phone number masking and PII scrubbing utilities."""

from __future__ import annotations

import re

# Matches Indian mobile numbers with optional +91 / 91 / 0 prefix, separators, or plain 10 digits.
_PHONE_PATTERN = re.compile(
    r"(?<!\d)(?:(?:\+?91|0)[\s\-]?)?([6-9]\d{9})(?!\d)"
)
# Fallback pattern for generic international E.164-like numbers (8 to 15 digits).
_GENERIC_E164_PATTERN = re.compile(r"(?<!\d)(\+\d{8,15})(?!\d)")


def mask_phone(phone: str) -> str:
    """Mask the middle digits of a phone number while keeping country prefix, first 2, and last 2 digits.

    Examples:
        `+919876543210` -> `+91-98XXXXXX10`
        `9876543210` -> `98XXXXXX10`
    """
    cleaned = re.sub(r"[\s\-()]", "", phone.strip())
    if not cleaned:
        return ""

    if cleaned.startswith("+91") and len(cleaned) == 13:
        local = cleaned[3:]
        return f"+91-{local[:2]}XXXXXX{local[-2:]}"
    if cleaned.startswith("91") and len(cleaned) == 12:
        local = cleaned[2:]
        return f"+91-{local[:2]}XXXXXX{local[-2:]}"
    if cleaned.startswith("0") and len(cleaned) == 11:
        local = cleaned[1:]
        return f"{local[:2]}XXXXXX{local[-2:]}"
    if len(cleaned) == 10 and cleaned.isdigit():
        return f"{cleaned[:2]}XXXXXX{cleaned[-2:]}"

    if len(cleaned) <= 4:
        return "X" * len(cleaned)
    return f"{cleaned[:2]}{'X' * (len(cleaned) - 4)}{cleaned[-2:]}"


def scrub_phones_in_text(text: str) -> str:
    """Replace any unmasked phone numbers inside free-form text with their masked form."""
    if not text:
        return text

    scrubbed = _PHONE_PATTERN.sub(lambda m: mask_phone(m.group(0)), text)
    scrubbed = _GENERIC_E164_PATTERN.sub(lambda m: mask_phone(m.group(0)), scrubbed)
    return scrubbed
