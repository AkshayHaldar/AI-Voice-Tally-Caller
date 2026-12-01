"""Unit tests for phone number masking and PII-safe logging."""

from __future__ import annotations

import io
import json
import logging
import sys
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path

SRC_DIR = Path(__file__).resolve().parents[1] / "src"
if str(SRC_DIR) not in sys.path:
    sys.path.insert(0, str(SRC_DIR))

from dani_voice.models.call import CallAuditLog, CallState, TurnRecord  # noqa: E402
from dani_voice.utils.logger import PhoneMaskingFilter, write_call_audit_log  # noqa: E402
from dani_voice.utils.masking import mask_phone, scrub_phones_in_text  # noqa: E402


class MaskingAndLoggerTests(unittest.TestCase):
    """Ensure full phone numbers are masked in strings, logs, and audit files."""

    def test_mask_phone_formats(self) -> None:
        self.assertEqual(mask_phone("+919876543210"), "+91-98XXXXXX10")
        self.assertEqual(mask_phone("9876543210"), "98XXXXXX10")
        self.assertEqual(mask_phone("09876543210"), "98XXXXXX10")

    def test_scrub_phones_in_text(self) -> None:
        raw = "Call lead Rahul at +91 9876543210 or alt 9123456789."
        scrubbed = scrub_phones_in_text(raw)
        self.assertNotIn("9876543210", scrubbed)
        self.assertNotIn("9123456789", scrubbed)
        self.assertIn("+91-98XXXXXX10", scrubbed)
        self.assertIn("91XXXXXX89", scrubbed)

    def test_logger_filter_masks_phone_in_message_and_args(self) -> None:
        stream = io.StringIO()
        handler = logging.StreamHandler(stream)
        handler.addFilter(PhoneMaskingFilter())

        test_logger = logging.getLogger("test.pii_mask")
        test_logger.handlers.clear()
        test_logger.setLevel(logging.INFO)
        test_logger.addHandler(handler)
        test_logger.propagate = False

        test_logger.info("Dialing %s for lead", "+919876543210")
        output = stream.getvalue()
        self.assertNotIn("9876543210", output)
        self.assertIn("+91-98XXXXXX10", output)

    def test_write_call_audit_log_masks_transcript(self) -> None:
        now = datetime(2026, 12, 1, 15, 0, tzinfo=timezone.utc)
        audit = CallAuditLog(
            call_id="call_test_01",
            lead_id="lead_01",
            phone_masked=mask_phone("+919876543210"),
            direction="outbound",
            started_at=now,
            final_state=CallState.ENDED,
            outcome="visit_booked",
            disclosure_delivered=True,
            turns=[
                TurnRecord(
                    turn_index=1,
                    timestamp=now,
                    state=CallState.CONFIRM_SITE_VISIT,
                    speaker="lead",
                    text="Mera number 9876543210 note kar lo.",
                    language="hinglish",
                )
            ],
        )
        with tempfile.TemporaryDirectory() as tmp:
            path = write_call_audit_log(audit, base_dir=tmp)
            content = path.read_text(encoding="utf-8")
            self.assertNotIn("9876543210", content)
            parsed = json.loads(content.strip())
            self.assertEqual(parsed["phone_masked"], "+91-98XXXXXX10")
            self.assertIn("98XXXXXX10", parsed["turns"][0]["text"])


if __name__ == "__main__":
    unittest.main()
