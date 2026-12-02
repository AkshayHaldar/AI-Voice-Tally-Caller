"""Optional Telegram Bot Notifier implementation."""

from __future__ import annotations

import httpx

from dani_voice.providers.base import NotificationEvent, Notifier
from dani_voice.providers.notifications.formatting import format_hot_lead_alert


class TelegramNotifier(Notifier):
    """Sends HOT lead alerts and digests via Telegram Bot `sendMessage` API."""

    provider_name = "telegram"

    def __init__(
        self,
        *,
        bot_token: str,
        chat_id: str,
        include_full_phone: bool = False,
        timeout_sec: float = 10.0,
        http_client: httpx.AsyncClient | None = None,
    ) -> None:
        self.bot_token = bot_token.strip()
        self.chat_id = chat_id.strip()
        self.include_full_phone = include_full_phone
        self.timeout_sec = timeout_sec
        self._external_client = http_client

    async def _post_message(self, text: str) -> None:
        if not self.bot_token or not self.chat_id:
            raise ValueError("TELEGRAM_BOT_TOKEN and TELEGRAM_CHAT_ID must be configured.")
        url = f"https://api.telegram.org/bot{self.bot_token}/sendMessage"
        payload = {"chat_id": self.chat_id, "text": text}
        if self._external_client is not None:
            resp = await self._external_client.post(url, json=payload)
            resp.raise_for_status()
            return
        async with httpx.AsyncClient(timeout=self.timeout_sec) as client:
            resp = await client.post(url, json=payload)
            resp.raise_for_status()

    async def notify(self, event: NotificationEvent) -> None:
        subject, body = format_hot_lead_alert(
            event,
            include_full_phone=self.include_full_phone,
        )
        await self._post_message(f"{subject}\n\n{body}")

    async def send_digest(self, subject: str, body: str) -> None:
        await self._post_message(f"{subject}\n\n{body}")

    async def health_check(self) -> tuple[bool, str]:
        if not self.bot_token or not self.chat_id:
            return False, "TELEGRAM_BOT_TOKEN or TELEGRAM_CHAT_ID is not set"
        return True, f"TelegramNotifier configured (chat_id={self.chat_id})"
