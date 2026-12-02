"""Unit tests for SMTP/Telegram Notifiers, full-phone toggle, crash isolation, and WARM digest."""

from __future__ import annotations

import sys
import tempfile
import unittest
from email.message import EmailMessage
from pathlib import Path
from typing import Any, ClassVar, Self

import httpx

SRC_DIR = Path(__file__).resolve().parents[1] / "src"
if str(SRC_DIR) not in sys.path:
    sys.path.insert(0, str(SRC_DIR))

from dani_voice.config import Settings
from dani_voice.core.knowledge_base import KnowledgeBase
from dani_voice.core.orchestrator import TextConversationOrchestrator
from dani_voice.core.post_call import finalize_and_persist_call
from dani_voice.models.lead import Lead, LeadContact, LeadSource
from dani_voice.providers.base import NotificationEvent, Notifier
from dani_voice.providers.factory import build_notifier
from dani_voice.providers.llm.mock import MockLLMProvider
from dani_voice.providers.notifications import (
    NullNotifier,
    SmtpEmailNotifier,
    TelegramNotifier,
    format_warm_digest,
    safe_notify,
)


class _FakeSMTP:
    sent_messages: ClassVar[list[EmailMessage]] = []

    def __init__(self, host: str, port: int, timeout: float = 15.0) -> None:
        self.host = host
        self.port = port
        self.tls_started = False
        self.logged_in = False

    def __enter__(self) -> Self:
        return self

    def __exit__(self, *args: object) -> None:
        return None

    def starttls(self) -> None:
        self.tls_started = True

    def login(self, user: str, password: str) -> None:
        self.logged_in = True

    def send_message(self, msg: EmailMessage) -> None:
        _FakeSMTP.sent_messages.append(msg)

    def noop(self) -> tuple[int, bytes]:
        return (250, b"OK")


class _FailingNotifier(Notifier):
    provider_name = "failing_smtp"

    async def notify(self, event: NotificationEvent) -> None:
        raise RuntimeError("SMTP server unreachable")

    async def health_check(self) -> tuple[bool, str]:
        return False, "down"


def _hot_event() -> NotificationEvent:
    return NotificationEvent(
        event_type="hot_lead_escalation",
        lead_id="lead_1",
        lead_name="Rahul Sharma",
        phone_masked="+91-98XXXXXX10",
        phone_e164="+919876543210",
        location="Greater Noida West",
        budget="75 lakh",
        bhk="3BHK flat",
        timeline="1 month",
        visit_slot="2026-12-06 11:00 AM",
        lead_score="HOT",
        summary="Outcome=visit_booked:HOT | Loc=Greater Noida West | Budget=75 lakh",
    )


class NotifierTests(unittest.IsolatedAsyncioTestCase):
    """Verify SMTP email alerts, optional full phone, WARM digest, and failure isolation."""

    async def test_smtp_alert_masks_phone_by_default_and_includes_all_fields(self) -> None:
        _FakeSMTP.sent_messages.clear()
        notifier = SmtpEmailNotifier(
            host="smtp.example.com",
            port=587,
            username="bot@example.com",
            password="secret",
            sender="bot@example.com",
            recipient="uncle@example.com",
            include_full_phone=False,
            smtp_factory=_FakeSMTP,  # type: ignore[arg-type]
        )
        await notifier.notify(_hot_event())
        self.assertEqual(len(_FakeSMTP.sent_messages), 1)
        msg = _FakeSMTP.sent_messages[0]
        body = msg.get_content()
        self.assertIn("Rahul Sharma", body)
        self.assertIn("+91-98XXXXXX10", body)
        self.assertIn("Greater Noida West", body)
        self.assertIn("75 lakh", body)
        self.assertIn("3BHK flat", body)
        self.assertIn("1 month", body)
        self.assertIn("2026-12-06 11:00 AM", body)
        self.assertIn("Outcome=visit_booked:HOT", body)
        self.assertNotIn("9876543210", body)

    async def test_smtp_alert_includes_full_phone_only_when_flag_true(self) -> None:
        _FakeSMTP.sent_messages.clear()
        notifier = SmtpEmailNotifier(
            host="smtp.example.com",
            recipient="uncle@example.com",
            include_full_phone=True,
            smtp_factory=_FakeSMTP,  # type: ignore[arg-type]
        )
        await notifier.notify(_hot_event())
        body = _FakeSMTP.sent_messages[0].get_content()
        self.assertIn("+919876543210", body)

    async def test_telegram_notifier_with_mocked_http(self) -> None:
        captured: list[dict[str, Any]] = []

        def handler(request: httpx.Request) -> httpx.Response:
            import json

            captured.append(json.loads(request.content.decode("utf-8")))
            return httpx.Response(200, json={"ok": True})

        notifier = TelegramNotifier(
            bot_token="bot-token",
            chat_id="12345",
            include_full_phone=False,
            http_client=httpx.AsyncClient(transport=httpx.MockTransport(handler)),
        )
        await notifier.notify(_hot_event())
        self.assertEqual(len(captured), 1)
        self.assertEqual(captured[0]["chat_id"], "12345")
        self.assertNotIn("9876543210", captured[0]["text"])

    async def test_alerts_disabled_returns_null_notifier_without_smtp_keys(self) -> None:
        settings = Settings(
            llm_provider="mock",
            stt_provider="mock",
            tts_provider="mock",
            lead_store_provider="local_json",
            notifier_provider="smtp",
            alerts_enabled=False,
            telephony_provider="mock",
        )
        notifier = build_notifier(settings)
        self.assertIsInstance(notifier, NullNotifier)
        await notifier.notify(_hot_event())

    async def test_alert_failure_never_crashes_call(self) -> None:
        ok = await safe_notify(_FailingNotifier(), _hot_event())
        self.assertFalse(ok)

        from datetime import UTC, datetime

        now = datetime.now(UTC)
        lead = Lead(
            lead_id="lead_fail_safe",
            created_at=now,
            updated_at=now,
            contact=LeadContact(
                full_name="Rahul",
                phone_e164="+919876543210",
                phone_masked="+91-98XXXXXX10",
            ),
            source=LeadSource(channel="website"),
        )
        orch = TextConversationOrchestrator(
            llm_provider=MockLLMProvider(),
            lead=lead,
            knowledge_base=KnowledgeBase.load(),
        )
        orch.start_call()
        orch.state_machine.apply_tool_call("save_lead_field", {"field": "budget_range", "value": "75 lakh"})
        orch.state_machine.apply_tool_call("save_lead_field", {"field": "buying_timeline", "value": "1 month"})
        orch.state_machine.apply_tool_call(
            "book_site_visit", {"date": "2026-12-06", "time_slot": "11:00 AM"}
        )

        with tempfile.TemporaryDirectory() as tmp:
            artifacts = await finalize_and_persist_call(
                orch,
                notifier=_FailingNotifier(),
                logs_dir=Path(tmp) / "logs",
                transcripts_dir=Path(tmp) / "transcripts",
            )
            self.assertFalse(artifacts.alert_sent)
            self.assertTrue(artifacts.transcript_path.is_file())

    async def test_warm_daily_digest_formatting_and_send(self) -> None:
        _FakeSMTP.sent_messages.clear()
        warm_rows = [
            {
                "full_name": "Priya",
                "phone_masked": "+91-98XXXXXX34",
                "phone_e164": "+919811122334",
                "location": "Techzone 4",
                "budget": "70 lakh",
                "bhk_property_type": "2BHK flat",
                "timeline": "5 months",
                "last_call_outcome": "ended:WARM",
                "last_summary": "Wants brochure first",
            }
        ]
        subject, body = format_warm_digest(warm_rows, include_full_phone=False)
        self.assertIn("1 WARM Lead", subject)
        self.assertIn("Priya", body)
        self.assertNotIn("9811122334", body)

        notifier = SmtpEmailNotifier(
            host="smtp.example.com",
            recipient="uncle@example.com",
            smtp_factory=_FakeSMTP,  # type: ignore[arg-type]
        )
        await notifier.send_digest(subject, body)
        self.assertEqual(len(_FakeSMTP.sent_messages), 1)


if __name__ == "__main__":
    unittest.main()
