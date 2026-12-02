"""Manager alert and daily digest notifier adapters."""

from dani_voice.providers.notifications.console import (
    ConsoleNotifier,
    NullNotifier,
    safe_notify,
)
from dani_voice.providers.notifications.formatting import (
    format_hot_lead_alert,
    format_warm_digest,
)
from dani_voice.providers.notifications.smtp_email import SmtpEmailNotifier
from dani_voice.providers.notifications.telegram import TelegramNotifier

__all__ = [
    "ConsoleNotifier",
    "NullNotifier",
    "SmtpEmailNotifier",
    "TelegramNotifier",
    "format_hot_lead_alert",
    "format_warm_digest",
    "safe_notify",
]
