"""The desktop's Stacks account: sign-in, tokens and sync (phase 7).

**Sign-in** is an authorization code with PKCE through a loopback redirect
(RFC 8252), as native apps do:

1. `start_sign_in` makes a random verifier and state and returns the web
   page to open: `{server}/desktop-signin?challenge=...&redirect_uri=...`.
   The redirect is this backend's own loopback address (`/auth/callback`).
2. The user signs in there (or already is) and approves. The page sends
   the browser to the loopback with a one-time code.
3. `finish_sign_in` checks the state, trades code + verifier for tokens,
   links this desktop to the account (`sync/linking.py`), and keeps the
   refresh token in the OS keyring. The access token lives in memory only.

**Sync** runs in the background every few minutes while signed in, and on
demand. A course syncs only after the user switches it on (DE-04).

Sign-out revokes the session on the server, forgets the keyring entry and
stops syncing; local data stays.
"""

from __future__ import annotations

import asyncio
import base64
import contextlib
import hashlib
import logging
import os
import secrets
import threading
import time
from dataclasses import dataclass
from typing import Any
from urllib.parse import urlencode

import httpx
from src.backend import ports
from src.backend.common import providers
from src.backend.common.db import connection
from src.backend.sync import client, linking

logger = logging.getLogger(__name__)

DEFAULT_SERVER = "http://127.0.0.1:8001"
REFRESH_KEY = "stacks-account-refresh"
PENDING_SECONDS = 600
SYNC_EVERY_SECONDS = 300
TIMEOUT = httpx.Timeout(30.0, connect=10.0)


class AccountError(RuntimeError):
    pass


@dataclass
class _Pending:
    verifier: str
    redirect_uri: str
    created: float


_pending: dict[str, _Pending] = {}
_access: dict[str, Any] = {"token": None, "expires": 0.0}
_lock = threading.Lock()


def server_url() -> str:
    """Where the account lives: `STACKS_SERVER_URL`, else the server this
    desktop is linked to, else the local development server."""
    configured = os.environ.get("STACKS_SERVER_URL", "").strip().rstrip("/")
    if configured:
        return configured
    with connection() as conn:
        linked = linking.setting(conn, linking.LINKED)
    if linked and linked.get("server"):
        return str(linked["server"]).rstrip("/")
    return DEFAULT_SERVER


def _challenge(verifier: str) -> str:
    digest = hashlib.sha256(verifier.encode("ascii")).digest()
    return base64.urlsafe_b64encode(digest).rstrip(b"=").decode("ascii")


def start_sign_in(callback_origin: str) -> str:
    now = time.monotonic()
    for state, pending in list(_pending.items()):
        if now - pending.created > PENDING_SECONDS:
            _pending.pop(state, None)
    verifier = secrets.token_urlsafe(64)
    state = secrets.token_urlsafe(24)
    redirect = f"{callback_origin.rstrip('/')}/auth/callback"
    _pending[state] = _Pending(verifier, redirect, now)
    query = urlencode(
        {"challenge": _challenge(verifier), "redirect_uri": redirect, "state": state}
    )
    return f"{server_url()}/desktop-signin?{query}"


def finish_sign_in(code: str, state: str) -> str:
    """Complete a sign-in this backend started. Returns the account email."""
    pending = _pending.pop(state, None)
    if pending is None or time.monotonic() - pending.created > PENDING_SECONDS:
        raise AccountError("this sign-in wasn't started here or has expired; try again")
    server = server_url()
    with httpx.Client(timeout=TIMEOUT) as http:
        token = http.post(
            f"{server}/api/auth/desktop/token",
            json={
                "code": code,
                "code_verifier": pending.verifier,
                "redirect_uri": pending.redirect_uri,
            },
        )
        if token.status_code != 200:
            raise AccountError(_detail(token, "sign-in failed; try again"))
        tokens = token.json()
        me = http.get(
            f"{server}/api/auth/me",
            headers={"Authorization": f"Bearer {tokens['access_token']}"},
        )
        if me.status_code != 200:
            raise AccountError(_detail(me, "couldn't read the account"))
        account = me.json()
    with connection() as conn:
        linking.link(conn, account["account_id"], account["email"], server)
        conn.commit()
    ports.secrets().set(REFRESH_KEY, tokens["refresh_token"])
    _remember(tokens)
    return str(account["email"])


def _detail(response: httpx.Response, fallback: str) -> str:
    try:
        detail = response.json().get("detail")
    except ValueError:
        detail = None
    return str(detail) if isinstance(detail, str) and detail else fallback


def _remember(tokens: dict[str, Any]) -> None:
    with _lock:
        _access["token"] = tokens["access_token"]
        # Renew a minute early; the server's clock decides validity anyway.
        _access["expires"] = time.time() + 14 * 60


def access_token() -> str | None:
    """A current access token, renewed with the keyring's refresh token when
    needed. None when signed out or the session ended."""
    with _lock:
        if _access["token"] and time.time() < float(_access["expires"]):
            return str(_access["token"])
    refresh = ports.secrets().get(REFRESH_KEY)
    if not refresh:
        return None
    try:
        with httpx.Client(timeout=TIMEOUT) as http:
            response = http.post(
                f"{server_url()}/api/auth/refresh", json={"refresh_token": refresh}
            )
    except httpx.HTTPError as err:
        logger.info("account token not renewed: %s", type(err).__name__)
        return None
    if response.status_code != 200:
        if response.status_code == 401:
            ports.secrets().delete(REFRESH_KEY)  # revoked or expired: sign in again
        return None
    tokens = response.json()
    ports.secrets().set(REFRESH_KEY, tokens["refresh_token"])
    _remember(tokens)
    return str(tokens["access_token"])


def sign_out() -> None:
    token = access_token()
    if token:
        try:
            with httpx.Client(timeout=TIMEOUT) as http:
                http.post(
                    f"{server_url()}/api/auth/logout",
                    headers={"Authorization": f"Bearer {token}"},
                )
        except httpx.HTTPError:
            logger.info(
                "sign-out not confirmed by the server; the token expires anyway"
            )
    with contextlib.suppress(Exception):  # already gone is fine
        ports.secrets().delete(REFRESH_KEY)
    with _lock:
        _access.update(token=None, expires=0.0)
    with connection() as conn:
        linking.unlink(conn)
        conn.commit()


class HttpTransport:
    """The hub's sync routes over HTTP with the account's bearer token."""

    def __init__(self, server: str) -> None:
        self._base = f"{server.rstrip('/')}/api"

    def _headers(self) -> dict[str, str]:
        token = access_token()
        if token is None:
            raise client.SyncHttpError(401, "sign in to sync")
        return {"Authorization": f"Bearer {token}"}

    def _check(self, response: httpx.Response) -> httpx.Response:
        if response.status_code >= 400:
            raise client.SyncHttpError(
                response.status_code, _detail(response, "sync failed")
            )
        return response

    def post(self, path: str, body: dict[str, Any]) -> dict[str, Any]:
        with httpx.Client(timeout=TIMEOUT) as http:
            response = http.post(self._base + path, json=body, headers=self._headers())
        return dict(self._check(response).json())

    def get(self, path: str, params: dict[str, Any]) -> dict[str, Any]:
        with httpx.Client(timeout=TIMEOUT) as http:
            response = http.get(
                self._base + path, params=params, headers=self._headers()
            )
        return dict(self._check(response).json())

    def put_bytes(self, path: str, data: bytes) -> None:
        with httpx.Client(timeout=httpx.Timeout(300.0, connect=10.0)) as http:
            response = http.put(
                self._base + path,
                content=data,
                headers=self._headers() | {"Content-Type": "application/octet-stream"},
            )
        self._check(response)

    def get_bytes(self, path: str) -> bytes:
        with httpx.Client(timeout=httpx.Timeout(300.0, connect=10.0)) as http:
            response = http.get(self._base + path, headers=self._headers())
        return self._check(response).content


_last: dict[str, Any] = {"at": None, "error": None, "report": None}
_sync_lock = threading.Lock()


def sync_now() -> client.Report:
    with _sync_lock:
        try:
            report = client.sync_round(HttpTransport(server_url()))
        except (client.SyncHttpError, httpx.HTTPError) as err:
            _last.update(at=time.time(), error=str(err))
            raise
        _last.update(at=time.time(), error=None, report=report)
        return report


def last_sync() -> dict[str, Any]:
    return dict(_last)


def linked() -> dict[str, Any] | None:
    with connection() as conn:
        value = linking.setting(conn, linking.LINKED)
    return dict(value) if value else None


async def run_forever(stop: asyncio.Event) -> None:
    """Background sync while signed in. A failure is recorded for the
    settings page and retried next time; it never stops local work."""
    while not stop.is_set():
        try:
            await asyncio.wait_for(stop.wait(), timeout=SYNC_EVERY_SECONDS)
            return
        except TimeoutError:
            pass
        if linked() is None or ports.secrets().get(REFRESH_KEY) is None:
            continue
        try:
            await asyncio.to_thread(sync_now)
        except Exception as err:  # noqa: BLE001 - recorded and retried
            logger.info("background sync failed: %s", type(err).__name__)


def install() -> None:
    """Let the "Stacks account" preset use this account."""
    providers.ACCOUNT.base_url = lambda: (
        f"{server_url()}/api/proxy/v1" if linked() else None
    )
    providers.ACCOUNT.token = lambda: access_token() if linked() else None
