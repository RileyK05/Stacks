"""Outgoing mail for the web edition (editions/web/mail.py): SMTP when it's
configured, the console outbox otherwise. No network: smtplib.SMTP is a
stand-in that records what it was asked to do."""

from __future__ import annotations

import smtplib
from email.message import EmailMessage
from typing import Any

import pytest
from src.backend.editions.web import mail


class _FakeSMTP:
    instances: list[_FakeSMTP] = []
    fail: bool = False

    def __init__(self, host: str, port: int, timeout: float) -> None:
        if _FakeSMTP.fail:
            raise ConnectionRefusedError("nothing listening")
        self.host, self.port, self.timeout = host, port, timeout
        self.sent: list[EmailMessage] = []
        self.calls: list[str] = []
        _FakeSMTP.instances.append(self)

    def __enter__(self) -> _FakeSMTP:
        return self

    def __exit__(self, *exc: object) -> None:
        return None

    def starttls(self) -> None:
        self.calls.append("starttls")

    def login(self, user: str, password: str) -> None:
        self.calls.append(f"login:{user}")

    def send_message(self, message: EmailMessage) -> Any:
        self.sent.append(message)


@pytest.fixture
def smtp(monkeypatch: pytest.MonkeyPatch) -> type[_FakeSMTP]:
    _FakeSMTP.instances = []
    _FakeSMTP.fail = False
    monkeypatch.setattr(smtplib, "SMTP", _FakeSMTP)
    for name in (
        "STACKS_SMTP_PORT",
        "STACKS_SMTP_USERNAME",
        "STACKS_SMTP_PASSWORD",
        "STACKS_SMTP_STARTTLS",
        "STACKS_MAIL_FROM",
    ):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("STACKS_SMTP_HOST", "localhost")
    monkeypatch.setenv("STACKS_PUBLIC_URL", "https://webstacks.app")
    mail.OUTBOX.clear()
    return _FakeSMTP


def test_without_smtp_messages_go_to_the_outbox(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.delenv("STACKS_SMTP_HOST", raising=False)
    mail.OUTBOX.clear()
    mail.send("a@example.edu", "Confirm your Stacks email", "link?token=abc")
    assert mail.OUTBOX == [
        ("a@example.edu", "Confirm your Stacks email", "link?token=abc")
    ]
    assert "[dev mail]" in capsys.readouterr().err


def test_with_smtp_the_message_is_sent_and_not_kept(
    smtp: type[_FakeSMTP], capsys: pytest.CaptureFixture[str]
) -> None:
    mail.send("a@example.edu", "Confirm your Stacks email", "link?token=abc")
    (server,) = smtp.instances
    assert (server.host, server.port) == ("localhost", 25)
    (message,) = server.sent
    assert message["From"] == "Stacks <no-reply@webstacks.app>"
    assert message["To"] == "a@example.edu"
    assert message["Message-ID"].endswith("@webstacks.app>")
    assert message["Date"]
    assert "token=abc" in message.get_content()
    # Tokens don't pile up in memory, and a sent body never reaches the log.
    assert mail.OUTBOX == []
    assert "token=abc" not in capsys.readouterr().err


def test_a_provider_with_starttls_and_a_login(
    smtp: type[_FakeSMTP], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("STACKS_SMTP_PORT", "587")
    monkeypatch.setenv("STACKS_SMTP_STARTTLS", "1")
    monkeypatch.setenv("STACKS_SMTP_USERNAME", "apikey")
    monkeypatch.setenv("STACKS_SMTP_PASSWORD", "not-a-real-secret")
    monkeypatch.setenv("STACKS_MAIL_FROM", "Stacks <hello@example.org>")
    mail.send("a@example.edu", "Reset your Stacks password", "link?token=xyz")
    (server,) = smtp.instances
    assert server.port == 587
    assert server.calls == ["starttls", "login:apikey"]
    assert server.sent[0]["From"] == "Stacks <hello@example.org>"


def test_a_failed_send_is_printed_for_the_operator_and_doesnt_raise(
    smtp: type[_FakeSMTP], capsys: pytest.CaptureFixture[str]
) -> None:
    smtp.fail = True
    mail.send("a@example.edu", "Confirm your Stacks email", "link?token=abc")
    err = capsys.readouterr().err
    assert "[unsent mail]" in err and "token=abc" in err
