"""Application logger with automatic phone PII masking and call audit writer."""

from __future__ import annotations

import logging
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from dani_voice.models.call import CallAuditLog
from dani_voice.utils.masking import scrub_phones_in_text


class PhoneMaskingFilter(logging.Filter):
    """Logging filter that scrubs raw phone numbers from messages and format arguments."""

    def filter(self, record: logging.LogRecord) -> bool:
        if isinstance(record.msg, str):
            record.msg = scrub_phones_in_text(record.msg)
        if record.args:
            if isinstance(record.args, tuple):
                record.args = tuple(
                    scrub_phones_in_text(arg) if isinstance(arg, str) else arg
                    for arg in record.args
                )
            elif isinstance(record.args, dict):
                record.args = {
                    k: scrub_phones_in_text(v) if isinstance(v, str) else v
                    for k, v in record.args.items()
                }
        return True


def get_logger(name: str, level: str = "INFO") -> logging.Logger:
    """Create or retrieve a configured logger with PII phone masking enabled."""
    logger = logging.getLogger(name)
    numeric_level = getattr(logging, level.upper(), logging.INFO)
    logger.setLevel(numeric_level)

    if not logger.handlers:
        handler = logging.StreamHandler()
        handler.setFormatter(
            logging.Formatter(
                fmt="%(asctime)s | %(levelname)-7s | %(name)s | %(message)s",
                datefmt="%Y-%m-%dT%H:%M:%S%z",
            )
        )
        handler.addFilter(PhoneMaskingFilter())
        logger.addHandler(handler)
        logger.propagate = False

    return logger


def write_call_audit_log(
    audit_log: CallAuditLog,
    base_dir: Path | str = Path("logs/calls"),
) -> Path:
    """Persist a completed call audit record as JSONL after scrubbing any PII in text fields."""
    date_folder = (audit_log.started_at or datetime.now(timezone.utc)).strftime("%Y-%m-%d")
    target_dir = Path(base_dir) / date_folder
    target_dir.mkdir(parents=True, exist_ok=True)

    safe_payload: dict[str, Any] = audit_log.model_dump(mode="json")
    for turn in safe_payload.get("turns", []):
        if isinstance(turn.get("text"), str):
            turn["text"] = scrub_phones_in_text(turn["text"])

    output_file = target_dir / f"{audit_log.call_id}.jsonl"
    import json

    with output_file.open("a", encoding="utf-8") as fh:
        fh.write(json.dumps(safe_payload, ensure_ascii=False) + "\n")
    return output_file
