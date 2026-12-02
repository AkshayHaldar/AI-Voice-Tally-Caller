"""Console, null, and crash-safe notification dispatch helpers."""

from __future__ import annotations

from dani_voice.providers.base import NotificationEvent, Notifier
from dani_voice.providers.notifications.formatting import format_hot_lead_alert
from dani_voice.utils.logger import get_logger

logger = get_logger("dani_voice.notifier")


class NullNotifier(Notifier):
    """No-op notifier used when `ALERTS_ENABLED=false` or `NOTIFIER_PROVIDER=none`."""

    provider_name = "none"

    async def notify(self, event: NotificationEvent) -> None:
        return None

    async def send_digest(self, subject: str, body: str) -> None:
        return None

    async def health_check(self) -> tuple[bool, str]:
        return True, "Alerts disabled (NullNotifier)"


class ConsoleNotifier(Notifier):
    """Logs formatted manager alerts to the application logger (always masked)."""

    provider_name = "console"

    def __init__(self, *, include_full_phone: bool = False) -> None:
        # Never leak raw phone into console logs even if flag is true.
        self.include_full_phone = False

    async def notify(self, event: NotificationEvent) -> None:
        subject, body = format_hot_lead_alert(event, include_full_phone=False)
        logger.info("%s\n%s", subject, body)

    async def send_digest(self, subject: str, body: str) -> None:
        logger.info("%s\n%s", subject, body)

    async def health_check(self) -> tuple[bool, str]:
        return True, "ConsoleNotifier ready"


async def safe_notify(notifier: Notifier | None, event: NotificationEvent) -> bool:
    """Dispatch an alert safely so any notifier outage never crashes a live call."""
    if notifier is None:
        return False
    try:
        await notifier.notify(event)
        return True
    except Exception as exc:  # noqa: BLE001
        logger.warning(
            "Alert delivery via '%s' failed (%s); continuing without interrupting call.",
            notifier.provider_name,
            exc,
        )
        return False
