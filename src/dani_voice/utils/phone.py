"""Indian phone number normalization and validation helpers."""

from __future__ import annotations

import re

_STRIP_CHARS_RE = re.compile(r"[\s\-().\u00a0\u200b-\u200d\ufeff]+")
_VALID_10_DIGIT_RE = re.compile(r"^[6-9]\d{9}$")


def normalize_indian_phone(raw: str | None) -> str | None:
    """Normalize an Indian mobile number to strict E.164 (`+91XXXXXXXXXX`).

    Accepts formats such as:
    - `+919876543210`
    - `+91 98765-43210`
    - `919876543210`
    - `09876543210`
    - `9876543210`

    Returns:
        Normalized `+91XXXXXXXXXX` string if valid, otherwise `None`.
    """
    if not raw:
        return None
    cleaned = _STRIP_CHARS_RE.sub("", str(raw).strip())
    if not cleaned:
        return None

    if cleaned.startswith("+91"):
        local = cleaned[3:]
    elif cleaned.startswith("91") and len(cleaned) == 12:
        local = cleaned[2:]
    elif cleaned.startswith("0") and len(cleaned) == 11:
        local = cleaned[1:]
    else:
        local = cleaned

    if _VALID_10_DIGIT_RE.match(local):
        return f"+91{local}"
    return None
