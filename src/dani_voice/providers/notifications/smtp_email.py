"""SMTP email Notifier implementation for instant HOT lead alerts and WARM digests."""

from __future__ import annotations

import asyncio
import smtplib
import ssl
from collections.abc import Callable
from contextlib import AbstractContextManager
from email.message import EmailMessage

from dani_voice.providers.base import NotificationEvent, Notifier
from dani_voice.providers.notifications.formatting import format_hot_lead_alert


class SmtpEmailNotifier(Notifier):
    """Sends HOT lead alerts and daily WARM digests via SMTP."""

    provider_name = "smtp"

    def __init__(
        self,
        *,
        host: str,
        port: int = 587,
        username: str = "",
        password: str = "",
        sender: str = "",
        recipient: str,
        use_tls: bool = True,
        include_full_phone: bool = False,
        timeout_sec: float = 15.0,
        smtp_factory: Callable[..., smtplib.SMTP] = smtplib.SMTP,
    ) -> None:
        self.host = host.strip()
        self.port = port
        self.username = username.strip()
        self.password = password
        self.sender = (sender or username).strip() or "noreply@danienterprises.local"
        self.recipient = recipient.strip()
        self.use_tls = use_tls
        self.include_full_phone = include_full_phone
        self.timeout_sec = timeout_sec
        self._smtp_factory = smtp_factory

    def _open_server(self) -> AbstractContextManager[smtplib.SMTP]:
        if self._smtp_factory is smtplib.SMTP and self.port == 465:
            return smtplib.SMTP_SSL(
                self.host,
                self.port,
                timeout=self.timeout_sec,
                context=ssl.create_default_context(),
            )
        return self._smtp_factory(self.host, self.port, timeout=self.timeout_sec)

    def _prepare_server(self, server: smtplib.SMTP) -> None:
        is_stdlib = self._smtp_factory is smtplib.SMTP
        if is_stdlib:
            server.ehlo()
        if self.use_tls and not (is_stdlib and self.port == 465):
            if is_stdlib:
                server.starttls(context=ssl.create_default_context())
                server.ehlo()
            else:
                server.starttls()
        if self.username and self.password:
            server.login(self.username, self.password)

    def _send_sync(self, subject: str, body: str) -> None:
        if not self.host or not self.recipient:
            raise ValueError("SMTP_HOST and ALERT_RECIPIENT_EMAIL must be configured.")

        msg = EmailMessage()
        msg["Subject"] = subject
        msg["From"] = self.sender
        msg["To"] = self.recipient
        msg.set_content(body)

        with self._open_server() as server:
            self._prepare_server(server)
            server.send_message(msg)

    async def notify(self, event: NotificationEvent) -> None:
        subject, body = format_hot_lead_alert(
            event,
            include_full_phone=self.include_full_phone,
        )
        await asyncio.to_thread(self._send_sync, subject, body)

    async def send_digest(self, subject: str, body: str) -> None:
        await asyncio.to_thread(self._send_sync, subject, body)

    async def health_check(self) -> tuple[bool, str]:
        if not self.host or not self.recipient:
            return False, "SMTP_HOST or ALERT_RECIPIENT_EMAIL is not set"

        def _probe() -> tuple[bool, str]:
            with self._open_server() as server:
                self._prepare_server(server)
                server.noop()
            return True, f"SMTP connected ({self.host}:{self.port} -> {self.recipient})"

        try:
            return await asyncio.to_thread(_probe)
        except Exception as exc:  # noqa: BLE001
            return False, f"SMTP check failed: {exc}"
