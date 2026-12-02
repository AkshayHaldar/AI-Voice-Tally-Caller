"""Shared formatting helpers for HOT lead instant alerts and WARM daily digests."""

from __future__ import annotations

from typing import Any

from dani_voice.providers.base import NotificationEvent


def format_hot_lead_alert(
    event: NotificationEvent,
    *,
    include_full_phone: bool = False,
) -> tuple[str, str]:
    """Render `(subject, body)` for a HOT lead alert.

    Includes `name`, `masked phone`, `location`, `budget`, `BHK`, `timeline`,
    `visit slot`, and a `one-line summary`. The raw `phone_e164` is included
    ONLY when `include_full_phone=True`.
    """
    subject = f"[HOT LEAD] {event.lead_name} ({event.phone_masked}) - Dani Enterprises"
    visit_slot = event.visit_slot
    if not visit_slot and event.booking and event.booking.booked:
        visit_slot = (
            f"{event.booking.preferred_date or ''} {event.booking.preferred_time_window or ''}".strip()
        )

    lines = [
        f"Name: {event.lead_name}",
        f"Masked Phone: {event.phone_masked}",
    ]
    if include_full_phone and event.phone_e164:
        lines.append(f"Full Phone (Private): {event.phone_e164}")
    lines.extend(
        [
            f"Location: {event.location or 'Not specified'}",
            f"Budget: {event.budget or 'Not specified'}",
            f"BHK / Property Type: {event.bhk or 'Not specified'}",
            f"Timeline: {event.timeline or 'Not specified'}",
            f"Site Visit Slot: {visit_slot or 'Not booked'}",
            f"Summary: {event.summary}",
        ]
    )
    return subject, "\n".join(lines)


def format_warm_digest(
    warm_leads: list[dict[str, Any]],
    *,
    include_full_phone: bool = False,
) -> tuple[str, str]:
    """Render `(subject, body)` for a daily digest of WARM leads."""
    count = len(warm_leads)
    subject = f"[Daily Digest] {count} WARM Lead(s) - Dani Enterprises"
    if count == 0:
        return subject, "No new WARM leads pending in today's digest."

    lines = [f"Daily WARM Leads Digest ({count} lead(s)):", "=" * 50]
    for idx, row in enumerate(warm_leads, start=1):
        phone_display = str(row.get("phone_masked") or "Unknown")
        if include_full_phone and row.get("phone_e164"):
            phone_display = f"{phone_display} | Full: {row['phone_e164']}"
        lines.append(
            f"{idx}. {row.get('full_name') or 'Lead'} | {phone_display} | "
            f"Loc: {row.get('location') or '-'} | Budget: {row.get('budget') or '-'} | "
            f"BHK: {row.get('bhk_property_type') or '-'} | "
            f"Timeline: {row.get('timeline') or '-'} | "
            f"Outcome: {row.get('last_call_outcome') or '-'}"
        )
        summary = str(row.get("last_summary") or "").strip()
        if summary:
            lines.append(f"   Summary: {summary}")
    return subject, "\n".join(lines)
