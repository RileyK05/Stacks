"""The web edition: accounts, metering, the proxy, own keys, logs (phase 4).

Runs against the real web app on Postgres (STACKS_TEST_PG_DSN). Model calls
go to a fake provider that records what it was asked, so the tests can see
which model and key the server chose. Security rules covered: 6 (another
account's data is not found), 7 (sign-in, sessions, CSRF, throttle,
revocation), 10 (assistant tools scoped to the actor), 11 (the proxy), 13
(own keys), 15 (logs), plus the tier budget and the global breaker.
"""

from __future__ import annotations

import logging
import re
from collections.abc import Iterator
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID

import pytest
from fastapi.testclient import TestClient
from tests.conftest import PG_DSN, _reset_postgres, needs_postgres

pytestmark = needs_postgres

PASSWORD = "correct horse battery"  # scan-secrets: allow


@dataclass
class FakeProvider:
    calls: list[dict[str, Any]] = field(default_factory=list)
    tokens: tuple[int, int] = (40, 10)

    def __call__(self, task, endpoint, prompt, *, images=None, response_schema=None):  # type: ignore[no-untyped-def]
        from src.backend.common import generation

        self.calls.append(
            {
                "task": task,
                "model": endpoint.model,
                "connection": endpoint.connection,
                "key": endpoint.api_key,
                "max_tokens": generation.max_output_tokens(10**9),
            }
        )
        return ("A grounded answer.", *self.tokens)


@pytest.fixture
def fake_provider(monkeypatch: pytest.MonkeyPatch) -> FakeProvider:
    from src.backend.common import provider

    fake = FakeProvider()
    monkeypatch.setattr(provider, "_call_provider", fake)
    return fake


@pytest.fixture
def web(
    monkeypatch: pytest.MonkeyPatch, _pg_schema: str, fake_provider: FakeProvider
) -> Iterator[TestClient]:
    import uuid

    from cryptography.fernet import Fernet
    from src.backend import ports
    from src.backend.editions.web import (
        accounts,
        auth_api,
        config,
        data_api,
        identity,
        proxy,
    )
    from src.backend.editions.web.app import create_web_app

    _reset_postgres(_pg_schema, str(uuid.uuid4()))
    monkeypatch.setenv("STACKS_PG_DSN", _pg_schema)
    monkeypatch.setenv("STACKS_KEY_ENCRYPTION_KEY", Fernet.generate_key().decode())
    monkeypatch.setenv("STACKS_COOKIE_SECURE", "0")
    monkeypatch.setenv("STACKS_PLATFORM_ANTHROPIC_KEY", "platform-test-key")
    fast = config.load_auth().model_copy(deep=True)
    fast.passwords.scrypt_n = 1024
    for module in (accounts, auth_api, data_api, identity, proxy):
        monkeypatch.setattr(module, "load_auth", lambda fast=fast: fast)
    identity.LIMITER.reset()
    accounts.OUTBOX.clear()
    try:
        with TestClient(create_web_app(), base_url="http://testserver") as client:
            yield client
    finally:
        ports.use_edition(None)


def _token_from_outbox(kind: str) -> str:
    from src.backend.editions.web import accounts

    body = next(
        body for _, subject, body in reversed(accounts.OUTBOX) if kind in subject
    )
    match = re.search(r"token=([\w-]+)", body)
    assert match is not None
    return match.group(1)


def _sign_up(web: TestClient, email: str, *, verify: bool = True) -> None:
    assert (
        web.post(
            "/api/auth/register", json={"email": email, "password": PASSWORD}
        ).status_code
        == 202
    )
    if verify:
        token = _token_from_outbox("Confirm")
        assert web.post("/api/auth/verify", json={"token": token}).status_code == 200


def _csrf(web: TestClient) -> dict[str, str]:
    return {"X-CSRF-Token": web.cookies.get("stacks_csrf", "")}


def _sign_in(web: TestClient, email: str) -> None:
    response = web.post("/api/auth/login", json={"email": email, "password": PASSWORD})
    assert response.status_code == 200, response.text


def _desktop_tokens(web: TestClient, email: str) -> dict[str, str]:
    response = web.post(
        "/api/auth/login",
        json={"email": email, "password": PASSWORD, "client": "desktop"},
    )
    assert response.status_code == 200, response.text
    return response.json()


# --- sign-in and sessions (rule 7) --------------------------------------------


def test_sign_up_verify_and_use_the_api_with_cookies(web: TestClient) -> None:
    _sign_up(web, "ada@example.edu")
    response = web.post(
        "/api/auth/login", json={"email": "Ada@Example.edu", "password": PASSWORD}
    )
    assert response.status_code == 200
    cookie = response.headers.get("set-cookie", "")
    assert (
        "stacks_access=" in cookie and "HttpOnly" in cookie and "SameSite=lax" in cookie
    )
    assert response.json()["access_token"] is None  # the browser never sees tokens
    me = web.get("/api/auth/me").json()
    assert me["email"] == "ada@example.edu" and me["email_verified"] is True
    assert web.get("/api/courses").json() == []
    assert web.post("/api/courses", json={"name": "Linear Algebra"}).status_code == 403
    created = web.post(
        "/api/courses", json={"name": "Linear Algebra"}, headers=_csrf(web)
    )
    assert created.status_code == 201, created.text


def test_requests_without_a_session_are_refused(web: TestClient) -> None:
    assert web.get("/api/courses").status_code == 401
    assert (
        web.get(
            "/api/courses", headers={"Authorization": "Bearer not-a-token"}
        ).status_code
        == 401
    )


def test_a_desktop_uses_bearer_tokens_without_csrf(web: TestClient) -> None:
    _sign_up(web, "desk@example.edu")
    tokens = _desktop_tokens(web, "desk@example.edu")
    web.cookies.clear()
    bearer = {"Authorization": f"Bearer {tokens['access_token']}"}
    assert (
        web.post("/api/courses", json={"name": "Physics"}, headers=bearer).status_code
        == 201
    )


def test_sign_in_answers_never_reveal_whether_an_email_exists(web: TestClient) -> None:
    _sign_up(web, "known@example.edu")
    wrong = web.post(
        "/api/auth/login",
        json={"email": "known@example.edu", "password": "nope-nope-nope"},
    )
    unknown = web.post(
        "/api/auth/login",
        json={"email": "nobody@example.edu", "password": "nope-nope-nope"},
    )
    assert wrong.status_code == unknown.status_code == 401
    assert wrong.json() == unknown.json()
    again = web.post(
        "/api/auth/register", json={"email": "known@example.edu", "password": PASSWORD}
    )
    assert again.status_code == 202  # same answer as a new address


def test_repeated_failures_lock_the_email_out(web: TestClient) -> None:
    _sign_up(web, "locked@example.edu")
    for _ in range(5):
        web.post(
            "/api/auth/login",
            json={"email": "locked@example.edu", "password": "wrong-password-1"},
        )
    locked = web.post(
        "/api/auth/login", json={"email": "locked@example.edu", "password": PASSWORD}
    )
    assert locked.status_code == 429


def test_refresh_rotates_and_a_reused_refresh_token_ends_the_session(
    web: TestClient,
) -> None:
    _sign_up(web, "rotate@example.edu")
    first = _desktop_tokens(web, "rotate@example.edu")
    second = web.post(
        "/api/auth/refresh", json={"refresh_token": first["refresh_token"]}
    ).json()
    assert second["refresh_token"] != first["refresh_token"]
    web.cookies.clear()
    ok = {"Authorization": f"Bearer {second['access_token']}"}
    assert web.get("/api/courses", headers=ok).status_code == 200
    # The old refresh token comes back: someone has a copy. The family ends.
    assert (
        web.post(
            "/api/auth/refresh", json={"refresh_token": first["refresh_token"]}
        ).status_code
        == 401
    )
    assert web.get("/api/courses", headers=ok).status_code == 401


def test_changing_the_password_signs_out_every_session(web: TestClient) -> None:
    _sign_up(web, "change@example.edu")
    desktop = _desktop_tokens(web, "change@example.edu")
    _sign_in(web, "change@example.edu")
    changed = web.post(
        "/api/auth/password",
        json={"current": PASSWORD, "new": "a brand new passphrase"},
        headers=_csrf(web),
    )
    assert changed.status_code == 204
    web.cookies.clear()
    assert (
        web.get(
            "/api/courses",
            headers={"Authorization": f"Bearer {desktop['access_token']}"},
        ).status_code
        == 401
    )


def test_a_new_confirmation_link_replaces_the_old_one(
    web: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    from src.backend.editions.web import accounts

    _sign_up(web, "late@example.edu", verify=False)
    first = _token_from_outbox("Confirm")
    _sign_in(web, "late@example.edu")
    assert web.get("/api/auth/me").json()["email_verified"] is False

    # Not without the CSRF token, and not twice in a row.
    assert web.post("/api/auth/verification/resend").status_code == 403
    too_soon = web.post("/api/auth/verification/resend", headers=_csrf(web))
    assert too_soon.status_code == 429
    # The wait it names comes from the configured cooldown (60 s).
    assert re.search(r"try again in (60|59) seconds", too_soon.json()["detail"])
    assert len([m for m in accounts.OUTBOX if "Confirm" in m[1]]) == 1

    patient = accounts.load_auth().model_copy(deep=True)
    patient.rate_limits.verification_resend_seconds = 1
    monkeypatch.setattr(accounts, "load_auth", lambda: patient)
    monkeypatch.setattr(
        accounts, "_now", lambda: datetime.now(UTC) + timedelta(seconds=5)
    )
    sent = web.post("/api/auth/verification/resend", headers=_csrf(web))
    assert sent.status_code == 202, sent.text
    to, _, body = accounts.OUTBOX[-1]
    assert to == "late@example.edu"
    second = _token_from_outbox("Confirm")
    assert second != first and "testserver/verify?token=" in body

    # Only the newest link works, and it works once.
    assert web.post("/api/auth/verify", json={"token": first}).status_code == 400
    assert web.post("/api/auth/verify", json={"token": second}).status_code == 200
    assert web.get("/api/auth/me").json()["email_verified"] is True
    again = web.post("/api/auth/verification/resend", headers=_csrf(web))
    assert again.status_code == 409


def test_a_confirmation_link_can_only_be_resent_by_its_own_account(
    web: TestClient,
) -> None:
    assert web.post("/api/auth/verification/resend").status_code in (401, 403)
    _sign_up(web, "owner@example.edu", verify=False)
    _sign_up(web, "other@example.edu")
    _sign_in(web, "other@example.edu")
    # A signed-in account can't name whose email is mailed: there is no body.
    response = web.post(
        "/api/auth/verification/resend",
        headers=_csrf(web),
        json={"email": "owner@example.edu"},
    )
    assert response.status_code == 409
    from src.backend.editions.web import accounts

    mailed = [m for m in accounts.OUTBOX if m[0] == "owner@example.edu"]
    assert len(mailed) == 1


def test_password_reset_by_email(web: TestClient) -> None:
    _sign_up(web, "forgot@example.edu")
    assert (
        web.post(
            "/api/auth/password-reset/request", json={"email": "forgot@example.edu"}
        ).status_code
        == 202
    )
    token = _token_from_outbox("Reset")
    new = "remembered at last 42"  # scan-secrets: allow
    assert (
        web.post(
            "/api/auth/password-reset/confirm", json={"token": token, "password": new}
        ).status_code
        == 200
    )
    assert (
        web.post(
            "/api/auth/password-reset/confirm", json={"token": token, "password": new}
        ).status_code
        == 400
    )
    assert (
        web.post(
            "/api/auth/login", json={"email": "forgot@example.edu", "password": new}
        ).status_code
        == 200
    )


# --- isolation (rules 6, 10) ----------------------------------------------------


def test_another_accounts_course_is_not_found(web: TestClient) -> None:
    _sign_up(web, "a@example.edu")
    _sign_in(web, "a@example.edu")
    course = web.post(
        "/api/courses", json={"name": "A-only"}, headers=_csrf(web)
    ).json()["course_id"]
    web.post("/api/auth/logout", headers=_csrf(web))
    web.cookies.clear()
    _sign_up(web, "b@example.edu")
    _sign_in(web, "b@example.edu")
    assert web.get(f"/api/courses/{course}").status_code == 404
    assert web.get("/api/courses").json() == []


def test_assistant_tools_cannot_read_another_accounts_passages(web: TestClient) -> None:
    from src.backend.common.db import connection
    from src.backend.ports.actor import Actor, bind
    from tests.factories import add_chunk, make_course

    _sign_up(web, "owner@example.edu")
    _sign_up(web, "other@example.edu")
    with bind(
        Actor(
            owner_id=_account_id("owner@example.edu"),
            edition="web",
            authenticated_by="session",
        )
    ):
        course = make_course("Owner's")
        chunk = add_chunk(course.course_id, "Owner's private passage")
    other = Actor(
        owner_id=_account_id("other@example.edu"),
        edition="web",
        authenticated_by="session",
    )
    from src.backend.common.queries import get

    with bind(other), connection() as conn:
        row = conn.execute(
            get("assistant", "read_passage"),
            {"chunk_id": chunk, "course_id": course.course_id},
        ).fetchone()
    assert row is None


def _account_id(email: str) -> UUID:
    from src.backend.common.db import connection
    from src.backend.ports.actor import system_scope

    with system_scope(), connection() as conn:
        row = conn.execute(
            "SELECT account_id FROM accounts WHERE email = ?", (email,)
        ).fetchone()
    return UUID(str(row["account_id"]))


# --- the proxy, metering and the breaker (rule 11) ------------------------------


def _proxy(web: TestClient, tokens: dict[str, str], **body: Any) -> Any:
    payload = {
        "model": "the-most-expensive-model",
        "messages": [{"role": "user", "content": "Explain eigenvalues."}],
        "max_tokens": 100000,
        **body,
    }
    return web.post(
        "/api/proxy/v1/chat/completions",
        json=payload,
        headers={
            "Authorization": f"Bearer {tokens['access_token']}",
            "X-Stacks-Task": "tutor_answer",
        },
    )


def test_a_proxied_call_is_routed_by_tier_capped_and_metered(
    web: TestClient, fake_provider: FakeProvider
) -> None:
    _sign_up(web, "proxy@example.edu")
    tokens = _desktop_tokens(web, "proxy@example.edu")
    web.cookies.clear()
    response = _proxy(web, tokens)
    assert response.status_code == 200, response.text
    assert response.json()["choices"][0]["message"]["content"] == "A grounded answer."
    call = fake_provider.calls[-1]
    assert call["model"] == "claude-haiku-5-5"  # the tier decides, not the request
    assert call["connection"] == "platform:anthropic"
    assert call["key"] == "platform-test-key"
    assert call["max_tokens"] <= 4096  # the per-task output cap
    usage = web.get(
        "/api/account/usage",
        headers={"Authorization": f"Bearer {tokens['access_token']}"},
    ).json()
    assert usage["tokens"]["spent"] == 50


def test_the_proxy_refuses_unknown_tasks(web: TestClient) -> None:
    _sign_up(web, "task@example.edu")
    tokens = _desktop_tokens(web, "task@example.edu")
    web.cookies.clear()
    response = web.post(
        "/api/proxy/v1/chat/completions",
        json={"messages": [{"role": "user", "content": "hi"}], "task": "mine_bitcoin"},
        headers={"Authorization": f"Bearer {tokens['access_token']}"},
    )
    assert response.status_code == 422


def test_no_platform_spend_before_the_email_is_confirmed(
    web: TestClient, fake_provider: FakeProvider
) -> None:
    _sign_up(web, "unverified@example.edu", verify=False)
    tokens = _desktop_tokens(web, "unverified@example.edu")
    web.cookies.clear()
    assert _proxy(web, tokens).status_code == 429
    assert fake_provider.calls == []


def test_the_weekly_budget_is_enforced(
    web: TestClient, fake_provider: FakeProvider
) -> None:
    from src.backend.editions.web import config

    _sign_up(web, "budget@example.edu")
    tokens = _desktop_tokens(web, "budget@example.edu")
    web.cookies.clear()
    fake_provider.tokens = (config.load_tiers().tiers["free"].weekly_tokens, 0)
    assert _proxy(web, tokens).status_code == 200
    refused = _proxy(web, tokens)
    assert refused.status_code == 429  # the desktop falls back to its own key/local
    assert "renew" in refused.json()["error"]["message"]


def test_the_global_breaker_stops_platform_calls_for_everyone(
    web: TestClient, fake_provider: FakeProvider, monkeypatch: pytest.MonkeyPatch
) -> None:
    from src.backend.editions.web import config, metering

    tiers = config.load_tiers().model_copy(deep=True)
    tiers.breaker.daily_platform_tokens = 60
    monkeypatch.setattr(metering, "load_tiers", lambda: tiers)
    _sign_up(web, "first@example.edu")
    _sign_up(web, "second@example.edu")
    first = _desktop_tokens(web, "first@example.edu")
    second = _desktop_tokens(web, "second@example.edu")
    web.cookies.clear()
    assert _proxy(web, first).status_code == 200  # 50 tokens
    assert _proxy(web, first).status_code == 200  # 100 >= 60 now
    stopped = _proxy(web, second)
    assert (
        stopped.status_code == 429 and "everyone" in stopped.json()["error"]["message"]
    )


def test_an_own_key_is_used_unmetered_and_never_shown_again(
    web: TestClient, fake_provider: FakeProvider
) -> None:
    from src.backend.common.db import connection
    from src.backend.ports.actor import Actor, bind

    _sign_up(web, "own@example.edu")
    tokens = _desktop_tokens(web, "own@example.edu")
    web.cookies.clear()
    auth = {"Authorization": f"Bearer {tokens['access_token']}"}
    secret = "sk-ant-" + "x" * 30 + "WXYZ"
    saved = web.put("/api/account/keys/anthropic", json={"key": secret}, headers=auth)
    assert saved.status_code == 200 and saved.json()["last4"] == "WXYZ"
    assert (
        secret not in saved.text
        and secret not in web.get("/api/account/keys", headers=auth).text
    )
    owner = Actor(
        owner_id=_account_id("own@example.edu"),
        edition="web",
        authenticated_by="session",
    )
    with bind(owner), connection() as conn:
        stored = conn.execute("SELECT ciphertext FROM account_keys").fetchone()
    assert secret.encode() not in bytes(stored["ciphertext"])
    assert _proxy(web, tokens).status_code == 200
    assert fake_provider.calls[-1]["connection"] == "own:anthropic"
    assert fake_provider.calls[-1]["key"] == secret
    usage = web.get("/api/account/usage", headers=auth).json()
    assert usage["tokens"]["spent"] == 0  # own-key calls are never counted
    assert set(usage) == {
        "tier",
        "email_verified",
        "week_start",
        "tokens",
        "ingestion_tokens",
        "storage_bytes",
    }
    # Only providers the tier actually routes to take an own key.
    offered = web.get("/api/account/keys/providers", headers=auth).json()
    assert offered == [{"preset": "anthropic", "label": "Anthropic"}]


def test_the_proxy_is_rate_limited(
    web: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    from src.backend.editions.web import config, proxy

    strict = config.load_auth().model_copy(deep=True)
    strict.rate_limits.proxy_per_minute = 2
    monkeypatch.setattr(proxy, "load_auth", lambda: strict)
    _sign_up(web, "rate@example.edu")
    tokens = _desktop_tokens(web, "rate@example.edu")
    web.cookies.clear()
    codes = [_proxy(web, tokens).status_code for _ in range(3)]
    assert codes == [200, 200, 429]


# --- the app's shape, secrets and logs (rules 1, 8, 15) --------------------------


def test_desktop_only_routes_are_not_mounted(web: TestClient) -> None:
    from src.backend.editions.web.app import web_routers

    paths = {route.path for router in web_routers() for route in router.routes}  # type: ignore[attr-defined]
    for desktop_only in (
        "/office",
        "/runtime",
        "/settings/backups",
        "/browser",
        "/canvas/sync",
        "/companion",
    ):
        assert not any(
            path.startswith(desktop_only) or desktop_only in path for path in paths
        ), desktop_only


def test_production_refuses_to_start_without_its_secrets(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from src.backend.common import config as app_config
    from src.backend.editions.web import config

    monkeypatch.setattr(
        app_config, "get_settings", lambda: type("S", (), {"app_env": "production"})()
    )
    monkeypatch.setenv("STACKS_PG_DSN", PG_DSN or "postgresql://x")
    monkeypatch.delenv("STACKS_KEY_ENCRYPTION_KEY", raising=False)
    with pytest.raises(
        config.InsecureConfigurationError, match="STACKS_KEY_ENCRYPTION_KEY"
    ):
        config.require_production_config()
    monkeypatch.setenv("STACKS_KEY_ENCRYPTION_KEY", "not-a-fernet-key")
    with pytest.raises(config.InsecureConfigurationError, match="valid Fernet"):
        config.require_production_config()

    from cryptography.fernet import Fernet

    monkeypatch.setenv("STACKS_KEY_ENCRYPTION_KEY", Fernet.generate_key().decode())
    monkeypatch.delenv("STACKS_COOKIE_SECURE", raising=False)
    monkeypatch.delenv("STACKS_PUBLIC_URL", raising=False)
    with pytest.raises(config.InsecureConfigurationError, match="STACKS_PUBLIC_URL"):
        config.require_production_config()
    monkeypatch.setenv("STACKS_PUBLIC_URL", "http://stacks.example")
    with pytest.raises(config.InsecureConfigurationError, match="https://"):
        config.require_production_config()
    monkeypatch.setenv("STACKS_PUBLIC_URL", "https://stacks.example/")
    config.require_production_config()
    assert config.public_url() == "https://stacks.example"


def test_email_links_use_the_public_url_not_the_host_header(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from src.backend.editions.web import auth_api
    from starlette.requests import Request

    spoofed = Request(
        {
            "type": "http",
            "scheme": "http",
            "server": ("internal", 80),
            "path": "/api/auth/password-reset/request",
            "headers": [(b"host", b"evil.example")],
        }
    )
    monkeypatch.delenv("STACKS_PUBLIC_URL", raising=False)
    # Development only: production refuses to start without the setting.
    assert auth_api._site(spoofed) == "http://evil.example"
    monkeypatch.setenv("STACKS_PUBLIC_URL", "https://stacks.example")
    assert auth_api._site(spoofed) == "https://stacks.example"


def test_logs_never_carry_tokens_keys_or_course_text(
    caplog: pytest.LogCaptureFixture,
) -> None:
    from src.backend.editions.web import logs

    logs.install()
    log = logging.getLogger("stacks.test")
    with caplog.at_level(logging.INFO, logger="stacks.test"):
        log.info("auth header Bearer %s", "abcdefghijklmnop12345")
        log.info("link /verify?token=%s", "secret-token-value")
        log.info("key %s", "sk-ant-" + "q" * 30)
        log.info("dsn postgresql://user:hunter2@db/x")  # scan-secrets: allow
        log.info("%s", "course text " * 400)
    text = caplog.text
    for leaked in ("abcdefghijklmnop12345", "secret-token-value", "q" * 30, "hunter2"):
        assert leaked not in text
    assert "[truncated]" in text


def test_scrubbed_access_logs_still_format_with_uvicorn() -> None:
    """uvicorn's access formatter unpacks five positional args; scrubbing
    must keep them (and still redact a token in the path)."""
    from src.backend.editions.web import logs
    from uvicorn.logging import AccessFormatter

    logs.install()
    record = logging.getLogRecordFactory()(
        "uvicorn.access",
        logging.INFO,
        __file__,
        1,
        '%s - "%s %s HTTP/%s" %d',
        ("127.0.0.1:5000", "GET", "/verify?token=secret-token-value", "1.1", 200),
        None,
    )
    line = AccessFormatter("%(client_addr)s %(request_line)s %(status_code)s").format(
        record
    )
    assert "GET /verify?token=[redacted]" in line and "200" in line
    assert "secret-token-value" not in line


# --- storage and the worker ------------------------------------------------------


def test_an_upload_over_the_cloud_storage_cap_is_refused(
    web: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    from src.backend.editions.web import config, metering

    tiers = config.load_tiers().model_copy(deep=True)
    tiers.tiers["free"].max_course_storage_bytes = 64
    monkeypatch.setattr(metering, "load_tiers", lambda: tiers)
    _sign_up(web, "files@example.edu")
    _sign_in(web, "files@example.edu")
    course = web.post(
        "/api/courses", json={"name": "Files"}, headers=_csrf(web)
    ).json()["course_id"]
    small = web.post(
        f"/api/courses/{course}/sources",
        files={"file": ("a.txt", b"short notes", "text/plain")},
        headers=_csrf(web),
    )
    assert small.status_code == 201, small.text
    big = web.post(
        f"/api/courses/{course}/sources",
        files={"file": ("b.txt", b"x" * 500, "text/plain")},
        headers=_csrf(web),
    )
    assert big.status_code == 413
    assert len(web.get(f"/api/courses/{course}/sources").json()) == 1


def test_a_course_downloads_as_a_course_file_only_for_its_owner(
    web: TestClient, tmp_path: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    import io
    import json
    import tempfile
    import zipfile

    from src.backend.editions.web import data_api, identity

    # Exports are built under a folder this test can inspect afterwards.
    exports = tmp_path / "exports"
    exports.mkdir()
    monkeypatch.setattr(tempfile, "tempdir", str(exports))

    _sign_up(web, "keeper@example.edu")
    _sign_in(web, "keeper@example.edu")
    course = web.post(
        "/api/courses", json={"name": "BIOL 201: Cells"}, headers=_csrf(web)
    ).json()["course_id"]
    uploaded = web.post(
        f"/api/courses/{course}/sources",
        files={"file": ("membrane.txt", b"The membrane is a bilayer.", "text/plain")},
        headers=_csrf(web),
    )
    assert uploaded.status_code == 201, uploaded.text
    artifact = web.post(
        f"/api/courses/{course}/artifacts",
        json={"kind": "doc", "title": "Study sheet"},
        headers=_csrf(web),
    )
    assert artifact.status_code == 201, artifact.text

    response = web.get(f"/api/courses/{course}/archive")
    assert response.status_code == 200, response.text
    assert response.headers["content-type"] == data_api.MEDIA_TYPE
    assert ".course" in response.headers["content-disposition"]
    with zipfile.ZipFile(io.BytesIO(response.content)) as archive:
        manifest = json.loads(archive.read("manifest.json"))
        assert manifest["format"] == "stacks/course"
        assert manifest["name"] == "BIOL 201: Cells"
        [source] = manifest["sources"]
        assert source["filename"] == "membrane.txt"
        assert archive.read(source["path"]) == b"The membrane is a bilayer."
        notebook = json.loads(archive.read("notebook.json"))
        assert "Study sheet" in json.dumps(notebook)
    # Nothing is left on the server once the download has been sent.
    assert list(exports.iterdir()) == []

    # Another account: the course is not found, and nothing is built.
    web.post("/api/auth/logout", headers=_csrf(web))
    _sign_up(web, "stranger@example.edu")
    _sign_in(web, "stranger@example.edu")
    assert web.get(f"/api/courses/{course}/archive").status_code == 404
    assert list(exports.iterdir()) == []

    # Each download zips the whole course, so they are rate limited.
    web.post("/api/auth/logout", headers=_csrf(web))
    _sign_in(web, "keeper@example.edu")
    identity.LIMITER.reset()
    allowed = data_api.load_auth().rate_limits.export_per_minute
    codes = [
        web.get(f"/api/courses/{course}/archive").status_code
        for _ in range(allowed + 1)
    ]
    assert codes == [200] * allowed + [429]
    assert list(exports.iterdir()) == []


def test_an_abandoned_or_orphaned_course_download_leaves_no_file(
    tmp_path: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    import os
    import tempfile
    import time

    from src.backend.editions.web import data_api

    monkeypatch.setattr(tempfile, "tempdir", str(tmp_path))

    # A client that stops reading: the generator is closed part-way.
    folder = tmp_path / f"{data_api.FOLDER_PREFIX}abandoned"
    folder.mkdir()
    archive = folder / "Course.course"
    archive.write_bytes(b"x" * (data_api.CHUNK_BYTES * 2 + 5))
    stream = data_api.stream_then_remove(archive, folder)
    assert len(next(stream)) == data_api.CHUNK_BYTES
    stream.close()
    assert not folder.exists()

    # A killed process leaves its folder; a later download sweeps it once it
    # is old, and leaves a fresh one (a download in progress) and anything
    # that isn't an export alone.
    orphan = tmp_path / f"{data_api.FOLDER_PREFIX}orphan"
    fresh = tmp_path / f"{data_api.FOLDER_PREFIX}fresh"
    unrelated = tmp_path / "upload-123.tmp"
    for path in (orphan, fresh, unrelated):
        path.mkdir()
    old = time.time() - data_api.STALE_AFTER_SECONDS - 60
    os.utime(orphan, (old, old))
    os.utime(unrelated, (old, old))
    data_api.sweep_stale_exports()
    assert not orphan.exists()
    assert fresh.exists() and unrelated.exists()


def test_the_worker_indexes_each_accounts_upload_as_that_account(
    web: TestClient,
) -> None:
    from src.backend.ingest import worker

    _sign_up(web, "worker@example.edu")
    _sign_in(web, "worker@example.edu")
    course = web.post(
        "/api/courses", json={"name": "Queue"}, headers=_csrf(web)
    ).json()["course_id"]
    uploaded = web.post(
        f"/api/courses/{course}/sources",
        files={
            "file": (
                "notes.txt",
                b"Eigenvalues scale eigenvectors. " * 20,
                "text/plain",
            )
        },
        headers=_csrf(web),
    )
    assert uploaded.status_code == 201, uploaded.text
    # The worker runs unbound, like the real worker process: it claims in the
    # system scope and indexes the source as its owner.
    attempted, succeeded = worker.process_batch(limit=5)
    assert (attempted, succeeded) == (1, 1)
    sources = web.get(f"/api/courses/{course}/sources").json()
    assert sources[0]["status"] == "indexed"


def test_maintenance_purges_every_accounts_due_courses_and_keeps_live_files(
    web: TestClient,
) -> None:
    from datetime import UTC, datetime, timedelta

    from src.backend.common import courses_repo, maintenance, storage
    from src.backend.common.db import connection
    from src.backend.ports.actor import Actor, bind

    _sign_up(web, "keep@example.edu")
    _sign_up(web, "gone@example.edu")
    keep = Actor(
        owner_id=_account_id("keep@example.edu"),
        edition="web",
        authenticated_by="session",
    )
    gone = Actor(
        owner_id=_account_id("gone@example.edu"),
        edition="web",
        authenticated_by="session",
    )
    with bind(keep):
        live = courses_repo.create_course("Live")
    live_file = storage.storage_root() / str(live.course_id) / "ignored-name.txt"
    live_file.parent.mkdir(parents=True, exist_ok=True)
    live_file.write_text("still mine")
    with bind(gone):
        trashed = courses_repo.create_course("Trashed")
        courses_repo.move_to_trash(
            trashed.course_id, now=datetime.now(UTC) - timedelta(days=60)
        )
    purged, _ = maintenance.run_once()  # unbound, like the worker
    assert purged == 1
    with bind(gone), connection() as conn:
        assert conn.execute("SELECT COUNT(*) AS n FROM courses").fetchone()["n"] == 0
    with bind(keep):
        assert courses_repo.get_course(live.course_id) is not None
    assert live_file.exists()


def test_the_orphan_sweep_refuses_to_run_outside_the_system_scope(
    web: TestClient,
) -> None:
    from datetime import timedelta

    from src.backend.common import courses_repo

    with pytest.raises(RuntimeError, match="system scope"):
        courses_repo.sweep_storage_orphans(min_age=timedelta(seconds=0))
