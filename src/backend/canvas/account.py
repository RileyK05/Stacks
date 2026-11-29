"""The Canvas account this machine is connected to.

Two ways in. A personal access token, where the school allows them; or the
session of a Canvas sign-in window in the desktop app (`src-tauri`
`canvas.rs`), where it does not. Either way the site and the account's
display name are settings and the credential is in the OS credential store
(`common/secrets`), like the model providers' keys, and connecting checks
it against Canvas before keeping it.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from typing import Literal

import httpx
from src.backend import ports
from src.backend.canvas.client import (
    CanvasClient,
    CanvasError,
    CanvasForbiddenError,
    normalize_host,
)
from src.backend.common import settings_repo

SECRET_NAME = "canvas-lms"
SESSION_SECRET_NAME = "canvas-lms-session"
_HOST = "canvas.host"
_USER = "canvas.user_name"
_METHOD = "canvas.method"

Method = Literal["token", "session"]

# Tests replace this with an httpx.MockTransport; None is the network.
transport_factory: Callable[[], httpx.BaseTransport | None] = lambda: None  # noqa: E731


class NotConnectedError(CanvasError):
    def __init__(self) -> None:
        super().__init__("Connect Canvas in Settings first.")


@dataclass(frozen=True)
class CanvasAccount:
    host: str
    user_name: str
    method: Method = "token"


def _method() -> Method:
    return "session" if settings_repo.get_setting(_METHOD) == "session" else "token"


def _secret(method: Method) -> str:
    return SESSION_SECRET_NAME if method == "session" else SECRET_NAME


def current() -> CanvasAccount | None:
    """The connected account, or None. A site with no token in the
    credential store (removed by hand) counts as not connected."""
    host = settings_repo.get_setting(_HOST)
    method = _method()
    if not host or ports.secrets().get(_secret(method)) is None:
        return None
    return CanvasAccount(str(host), str(settings_repo.get_setting(_USER) or ""), method)


def client() -> CanvasClient:
    """A client for the connected account."""
    host = settings_repo.get_setting(_HOST)
    method = _method()
    credential = ports.secrets().get(_secret(method)) if host else None
    if not host or not credential:
        raise NotConnectedError()
    if method == "session":
        return CanvasClient(str(host), cookie=credential, transport=transport_factory())
    return CanvasClient(str(host), credential, transport=transport_factory())


def _verified(probe: CanvasClient) -> str:
    """The signed-in user's display name, or why Canvas will not say."""
    with probe:
        try:
            me = probe.get("users/self")
        except CanvasForbiddenError as err:
            # No such API here: the address is not a Canvas site.
            raise CanvasError(
                f"{probe.host} does not look like a Canvas site."
            ) from err
    if not isinstance(me, dict):
        return ""
    return str(me.get("short_name") or me.get("name") or "")


def _keep(origin: str, name: str, method: Method, credential: str) -> CanvasAccount:
    ports.secrets().set(_secret(method), credential)
    # One way in at a time: the other credential is forgotten.
    ports.secrets().delete(_secret("token" if method == "session" else "session"))
    settings_repo.put_setting(_HOST, origin)
    settings_repo.put_setting(_USER, name)
    settings_repo.put_setting(_METHOD, method)
    return CanvasAccount(origin, name, method)


def connect(host: str, token: str) -> CanvasAccount:
    """Check the token with Canvas, then keep it. Raises CanvasHostError,
    CanvasAuthError or CanvasUnavailableError and keeps nothing."""
    origin = normalize_host(host)
    token = token.strip()
    name = _verified(CanvasClient(origin, token, transport=transport_factory()))
    return _keep(origin, name, "token", token)


def connect_session(host: str, cookie: str) -> CanvasAccount:
    """Check a sign-in window's session cookie with Canvas, then keep it.
    Raises as `connect` does; CanvasAuthError means the window has not
    finished signing in."""
    origin = normalize_host(host)
    cookie = cookie.strip()
    name = _verified(CanvasClient(origin, cookie=cookie, transport=transport_factory()))
    return _keep(origin, name, "session", cookie)


def disconnect() -> None:
    """Forget the credential. Linked courses keep their links and synced
    material; connecting again resumes their syncs."""
    ports.secrets().delete(SECRET_NAME)
    ports.secrets().delete(SESSION_SECRET_NAME)
    settings_repo.delete_setting(_HOST)
    settings_repo.delete_setting(_USER)
    settings_repo.delete_setting(_METHOD)
