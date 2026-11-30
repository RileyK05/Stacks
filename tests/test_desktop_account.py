"""The desktop's Stacks account: sign-in, the callback, sign-out and the
"Stacks account" preset (phase 7). The web server is a stub here; the real
round trip is in tests/test_sync.py."""

from __future__ import annotations

import base64
import hashlib
from typing import Any
from urllib.parse import parse_qs, urlsplit
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient


@pytest.fixture
def app_client() -> TestClient:
    from src.backend.main import create_app

    return TestClient(create_app(), base_url="http://127.0.0.1:47000")


class _Response:
    def __init__(self, status: int, body: dict[str, Any]) -> None:
        self.status_code = status
        self._body = body

    def json(self) -> dict[str, Any]:
        return self._body


class _FakeServer:
    """Stands in for httpx.Client against the web server."""

    def __init__(self, account_id: str) -> None:
        self.account_id = account_id
        self.calls: list[tuple[str, dict[str, Any]]] = []
        self.verifier_ok = True

    def __call__(self, *args: Any, **kwargs: Any) -> _FakeServer:
        return self

    def __enter__(self) -> _FakeServer:
        return self

    def __exit__(self, *exc: object) -> None:
        return None

    def post(self, url: str, json: Any = None, headers: Any = None) -> _Response:
        self.calls.append((url, json or {}))
        if url.endswith("/api/auth/desktop/token"):
            if not self.verifier_ok:
                return _Response(400, {"detail": "sign-in expired"})
            return _Response(
                200,
                {"access_token": "acc-1", "refresh_token": "ref-1", "expires_at": "x"},
            )
        if url.endswith("/api/auth/refresh"):
            return _Response(
                200,
                {"access_token": "acc-2", "refresh_token": "ref-2", "expires_at": "x"},
            )
        if url.endswith("/api/auth/logout"):
            return _Response(204, {})
        raise AssertionError(url)

    def get(self, url: str, headers: Any = None, params: Any = None) -> _Response:
        self.calls.append((url, {}))
        assert url.endswith("/api/auth/me")
        return _Response(
            200,
            {
                "account_id": self.account_id,
                "email": "me@example.edu",
                "tier": "free",
                "email_verified": True,
            },
        )


@pytest.fixture
def server(monkeypatch: pytest.MonkeyPatch) -> _FakeServer:
    from src.backend.editions.desktop import account

    fake = _FakeServer(str(uuid4()))
    monkeypatch.setattr(account.httpx, "Client", fake)
    account._pending.clear()
    account._access.update(token=None, expires=0.0)
    return fake


def _start(app_client: TestClient) -> dict[str, str]:
    r = app_client.post("/api/account/sign-in")
    assert r.status_code == 200
    query = parse_qs(urlsplit(r.json()["url"]).query)
    return {k: v[0] for k, v in query.items()}


def test_signed_out_by_default(app_client: TestClient) -> None:
    status = app_client.get("/api/account").json()
    assert status["signed_in"] is False
    assert status["courses"] == []


def test_sign_in_opens_the_web_page_with_a_pkce_challenge(
    app_client: TestClient, server: _FakeServer
) -> None:
    from src.backend.editions.desktop import account

    params = _start(app_client)
    assert params["redirect_uri"] == "http://127.0.0.1:47000/auth/callback"
    pending = account._pending[params["state"]]
    digest = hashlib.sha256(pending.verifier.encode()).digest()
    assert params["challenge"] == base64.urlsafe_b64encode(digest).rstrip(b"=").decode()
    assert pending.verifier not in str(params)  # the verifier never leaves


def test_the_callback_finishes_only_a_sign_in_started_here(
    app_client: TestClient, server: _FakeServer
) -> None:
    r = app_client.get("/auth/callback", params={"code": "c" * 20, "state": "made-up"})
    assert r.status_code == 400
    assert r.headers["content-security-policy"].startswith("default-src 'none'")
    assert server.calls == []
    assert app_client.get("/api/account").json()["signed_in"] is False


def test_signing_in_links_the_desktop_and_keeps_only_the_refresh_token(
    app_client: TestClient, server: _FakeServer, _memory_keyring: dict[str, str]
) -> None:
    from src.backend.common import courses_repo

    courses_repo.create_course("Biology")
    params = _start(app_client)
    r = app_client.get(
        "/auth/callback", params={"code": "c" * 20, "state": params["state"]}
    )
    assert r.status_code == 200 and "me@example.edu" in r.text
    token_call = next(
        body for url, body in server.calls if url.endswith("/desktop/token")
    )
    assert token_call["redirect_uri"] == params["redirect_uri"]
    assert "ref-1" in _memory_keyring.values()
    assert "acc-1" not in _memory_keyring.values()
    status = app_client.get("/api/account").json()
    assert status["signed_in"] and status["email"] == "me@example.edu"
    # DE-04: nothing syncs until the user switches a course on.
    assert [c["cloud"] for c in status["courses"]] == [False]
    # A state works once.
    again = app_client.get(
        "/auth/callback", params={"code": "c" * 20, "state": params["state"]}
    )
    assert again.status_code == 400


def test_switching_a_course_on_snapshots_it(
    app_client: TestClient, server: _FakeServer
) -> None:
    from src.backend.common import courses_repo
    from src.backend.common.db import connection

    course = courses_repo.create_course("Biology")
    params = _start(app_client)
    app_client.get(
        "/auth/callback", params={"code": "c" * 20, "state": params["state"]}
    )
    r = app_client.put(f"/api/account/courses/{course.course_id}", json={"cloud": True})
    assert r.status_code == 204
    with connection() as conn:
        logged = conn.execute(
            "SELECT table_name FROM change_log WHERE table_name = 'courses'"
        ).fetchall()
    assert len(logged) == 1
    assert app_client.get("/api/account").json()["courses"][0]["cloud"] is True


def test_a_failed_exchange_leaves_the_desktop_signed_out(
    app_client: TestClient, server: _FakeServer
) -> None:
    server.verifier_ok = False
    params = _start(app_client)
    r = app_client.get(
        "/auth/callback", params={"code": "c" * 20, "state": params["state"]}
    )
    assert r.status_code == 400
    assert app_client.get("/api/account").json()["signed_in"] is False


def test_sign_out_revokes_forgets_and_keeps_local_data(
    app_client: TestClient, server: _FakeServer, _memory_keyring: dict[str, str]
) -> None:
    from src.backend.common import courses_repo

    courses_repo.create_course("Biology")
    params = _start(app_client)
    app_client.get(
        "/auth/callback", params={"code": "c" * 20, "state": params["state"]}
    )
    assert app_client.post("/api/account/sign-out").status_code == 204
    assert any(url.endswith("/api/auth/logout") for url, _ in server.calls)
    assert "ref-1" not in _memory_keyring.values()
    assert app_client.get("/api/account").json()["signed_in"] is False
    assert [c.name for c in courses_repo.list_courses()] == ["Biology"]


def test_the_account_preset_resolves_only_while_signed_in(
    app_client: TestClient, server: _FakeServer
) -> None:
    from src.backend.common import providers
    from src.backend.editions.desktop import account

    account.install()
    choice = providers.ProviderChoice(preset=providers.STACKS_ACCOUNT)
    assert providers.resolve_choice(choice) is None
    params = _start(app_client)
    app_client.get(
        "/auth/callback", params={"code": "c" * 20, "state": params["state"]}
    )
    resolved = providers.resolve_choice(choice)
    assert resolved is not None
    assert resolved.base_url == "http://127.0.0.1:8001/api/proxy/v1"
    assert resolved.api_key == "acc-1"
    assert not resolved.is_local
