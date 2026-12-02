"""Masked call transcript writer saving transcripts under `data/transcripts/`."""

from __future__ import annotations

import re
from datetime import UTC, datetime
from pathlib import Path

from dani_voice.models.call import CallAuditLog
from dani_voice.utils.masking import mask_phone, scrub_phones_in_text

DEFAULT_TRANSCRIPTS_DIR = Path("data/transcripts")
_SAFE_FILENAME_RE = re.compile(r"[^A-Za-z0-9._+-]+")


def _safe_masked_filename_part(phone_masked: str) -> str:
    """Ensure the phone portion of a transcript filename is strictly masked and filesystem-safe."""
    masked = mask_phone(phone_masked) if not ("X" in phone_masked) else phone_masked
    scrubbed = scrub_phones_in_text(masked or "unknown")
    cleaned = _SAFE_FILENAME_RE.sub("_", scrubbed).strip("_")
    return cleaned or "unknown"


def save_transcript(
    audit_log: CallAuditLog,
    *,
    transcripts_dir: Path | str = DEFAULT_TRANSCRIPTS_DIR,
    lead_name: str | None = None,
    lead_score: str | None = None,
) -> Path:
    """Save a masked, human-readable call transcript to `data/transcripts/`.

    Filenames never contain raw phone numbers; they use `<timestamp>_<masked_phone>_<call_id>.txt`.
    All dialogue text and metadata are scrubbed via `scrub_phones_in_text()`.
    """
    target_dir = Path(transcripts_dir)
    target_dir.mkdir(parents=True, exist_ok=True)

    started = audit_log.started_at or datetime.now(UTC)
    ts_prefix = started.strftime("%Y%m%d_%H%M%S")
    masked_part = _safe_masked_filename_part(audit_log.phone_masked)
    call_id_safe = _SAFE_FILENAME_RE.sub("_", audit_log.call_id).strip("_") or "call"
    filename = f"{ts_prefix}_{masked_part}_{call_id_safe}.txt"
    out_path = target_dir / filename

    lines = [
        f"Call ID: {audit_log.call_id}",
        f"Timestamp: {started.isoformat()}",
        f"Masked Phone: {scrub_phones_in_text(audit_log.phone_masked)}",
        f"Lead Name: {scrub_phones_in_text(lead_name or 'Unknown')}",
        f"Direction: {audit_log.direction}",
        f"Duration (sec): {audit_log.duration_sec}",
        f"Outcome: {audit_log.outcome}",
        f"Lead Score: {lead_score or 'N/A'}",
        "-" * 60,
    ]
    for turn in audit_log.turns:
        speaker_label = "RIYA" if turn.speaker == "agent" else "CALLER"
        turn_ts = turn.timestamp.strftime("%H:%M:%S")
        safe_text = scrub_phones_in_text(turn.text)
        lines.append(f"[{turn_ts}] {speaker_label} ({turn.state.value}): {safe_text}")

    out_path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return out_path
