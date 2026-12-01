"""Outgoing mail for the web edition: account confirmation, password resets
and the "someone used your email" notice.

With `STACKS_SMTP_HOST` set, messages go out over SMTP. On the single server
(docs/deploy-vps.md) that's the local send-only Postfix, which signs them
with DKIM; any provider's SMTP works the same way by setting the host, port,
credentials and STARTTLS. Without it (local runs, tests), messages are kept
in `OUTBOX` and printed to stderr.

A message can carry a one-time token, so a sent message's body is never
logged. If sending fails, the message is printed to stderr instead (the
server's journal), so an operator can still hand the link over; the caller's
answer doesn't change, so a failure can't be used to probe for accounts.
"""

from __future__ import annotations

import logging
import os
import smtplib
import sys
from dataclasses import dataclass
from email.message import EmailMessage
from email.utils import formatdate, make_msgid, parseaddr
from urllib.parse import urlsplit

logger = logging.getLogger(__name__)

OUTBOX: list[tuple[str, str, str]] = []

SMTP_TIMEOUT_SECONDS = 15


@dataclass(frozen=True)
class SmtpSettings:
    host: str
    port: int
    sender: str
    username: str | None
    password: str | None
    starttls: bool


def smtp_settings() -> SmtpSettings | None:
    host = os.environ.get("STACKS_SMTP_HOST", "").strip()
    if not host:
        return None
    sender = os.environ.get("STACKS_MAIL_FROM", "").strip() or _default_sender()
    return SmtpSettings(
        host=host,
        port=int(os.environ.get("STACKS_SMTP_PORT", "").strip() or 25),
        sender=sender,
        username=os.environ.get("STACKS_SMTP_USERNAME", "").strip() or None,
        password=os.environ.get("STACKS_SMTP_PASSWORD") or None,
        starttls=os.environ.get("STACKS_SMTP_STARTTLS", "").strip() == "1",
    )


def _default_sender() -> str:
    host = urlsplit(os.environ.get("STACKS_PUBLIC_URL", "")).hostname or "localhost"
    return f"Stacks <no-reply@{host}>"


def build_message(
    settings: SmtpSettings, to: str, subject: str, body: str
) -> EmailMessage:
    domain = parseaddr(settings.sender)[1].rpartition("@")[2] or None
    message = EmailMessage()
    message["From"] = settings.sender
    message["To"] = to
    message["Subject"] = subject
    message["Date"] = formatdate(localtime=False, usegmt=True)
    message["Message-ID"] = make_msgid(domain=domain)
    # Transactional mail: no auto-replies (vacation notices) back to no-reply.
    message["Auto-Submitted"] = "auto-generated"
    message.set_content(body)
    return message


def send(to: str, subject: str, body: str) -> None:
    settings = smtp_settings()
    if settings is None:
        _to_console(to, subject, body)
        return
    try:
        message = build_message(settings, to, subject, body)
        with smtplib.SMTP(
            settings.host, settings.port, timeout=SMTP_TIMEOUT_SECONDS
        ) as smtp:
            if settings.starttls:
                smtp.starttls()
            if settings.username and settings.password:
                smtp.login(settings.username, settings.password)
            smtp.send_message(message)
    except (OSError, smtplib.SMTPException):
        logger.exception("sending mail (%s) failed; printing it instead", subject)
        print(f"[unsent mail] to={to} subject={subject}\n{body}\n", file=sys.stderr)


def _to_console(to: str, subject: str, body: str) -> None:
    OUTBOX.append((to, subject, body))
    print(f"[dev mail] to={to} subject={subject}\n{body}\n", file=sys.stderr)
