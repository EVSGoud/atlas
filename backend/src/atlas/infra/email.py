"""Outgoing email. SMTP works with every provider (SES, Postmark, SendGrid, Mailgun) and with Mailpit
locally. Without an SMTP host (local mode), messages are written to the log instead."""
from __future__ import annotations

import asyncio
import smtplib
import ssl
from dataclasses import dataclass
from email.message import EmailMessage
from typing import Protocol

from atlas.core.config import Settings
from atlas.core.logging import get_logger

log = get_logger("atlas.email")


@dataclass
class Email:
    to: str
    subject: str
    text: str
    html: str = ""


class Mailer(Protocol):
    async def send(self, msg: Email) -> None: ...


class SmtpMailer:
    def __init__(self, settings: Settings) -> None:
        self.s = settings

    def _send(self, msg: Email) -> None:
        m = EmailMessage()
        m["From"], m["To"], m["Subject"] = self.s.email_from, msg.to, msg.subject
        m.set_content(msg.text)
        if msg.html:
            m.add_alternative(msg.html, subtype="html")
        ctx = ssl.create_default_context()
        if self.s.smtp_security == "ssl":
            smtp: smtplib.SMTP = smtplib.SMTP_SSL(self.s.smtp_host, self.s.smtp_port, timeout=15, context=ctx)
        else:
            smtp = smtplib.SMTP(self.s.smtp_host, self.s.smtp_port, timeout=15)
        with smtp:
            if self.s.smtp_security == "starttls":
                smtp.starttls(context=ctx)
            if self.s.smtp_username:
                smtp.login(self.s.smtp_username, self.s.smtp_password)
            smtp.send_message(m)

    async def send(self, msg: Email) -> None:
        await asyncio.to_thread(self._send, msg)


class LogMailer:
    """Local mode without SMTP: the link shows up in the server log."""

    async def send(self, msg: Email) -> None:
        log.info("email to %s: %s\n%s", msg.to, msg.subject, msg.text)


class MemoryMailer:
    """Tests: keeps what was sent."""

    def __init__(self) -> None:
        self.sent: list[Email] = []

    async def send(self, msg: Email) -> None:
        self.sent.append(msg)


def make_mailer(settings: Settings) -> Mailer:
    return SmtpMailer(settings) if settings.smtp_host else LogMailer()
