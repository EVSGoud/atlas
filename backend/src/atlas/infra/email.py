"""Account emails (verification, password reset) for the optional several-accounts setup. Nothing is ever
sent off this computer: each message is written to Atlas's log, where the person running Atlas finds the link."""
from __future__ import annotations

from dataclasses import dataclass
from typing import Protocol

from atlas.core.logging import get_logger

log = get_logger("atlas.email")


@dataclass
class Email:
    to: str
    subject: str
    text: str
    html: str = ""


class Mailer(Protocol):
    async def send(self, msg: Email) -> None:
        """Send an email."""


class LogMailer:
    """The link shows up in Atlas's log on this computer."""

    async def send(self, msg: Email) -> None:
        """Write the email to the log instead of sending it."""
        log.info("email to %s: %s\n%s", msg.to, msg.subject, msg.text)


class MemoryMailer:
    """Tests: keeps what was sent."""

    def __init__(self) -> None:
        self.sent: list[Email] = []

    async def send(self, msg: Email) -> None:
        """Keep the email in memory (tests read it from `sent`)."""
        self.sent.append(msg)


def make_mailer() -> Mailer:
    """The mailer Atlas uses: one that writes emails to the log."""
    return LogMailer()
