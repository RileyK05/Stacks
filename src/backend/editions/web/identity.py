"""Who a web request acts for, CSRF, and rate limits (security rules 5, 7, 11).

- The browser holds an **HttpOnly, Secure, SameSite=Lax** access cookie
  (`stacks_access`) plus a readable CSRF cookie (`stacks_csrf`). Every
  cookie-authenticated request that changes state must echo the CSRF value
  in `X-CSRF-Token` (double-submit): another site can make the browser send
  the cookie but can't read it to copy it into a header.
- A desktop sends `Authorization: Bearer <access token>` instead. No
  ambient credential travels with it, so CSRF doesn't apply.
- The actor always comes from a verified token, never from anything the
  client claims about itself.
"""

from __future__ import annotations

import hmac
import time
from collections import defaultdict, deque
from threading import Lock

from fastapi import HTTPException, Request, status
from src.backend.editions.web import accounts
from src.backend.editions.web.config import load_auth
from src.backend.ports.actor import Actor

ACCESS_COOKIE = "stacks_access"
REFRESH_COOKIE = "stacks_refresh"
CSRF_COOKIE = "stacks_csrf"
CSRF_HEADER = "X-CSRF-Token"
SAFE_METHODS = frozenset({"GET", "HEAD", "OPTIONS"})


def _bearer(request: Request) -> str | None:
    header = request.headers.get("authorization", "")
    scheme, _, token = header.partition(" ")
    return token.strip() if scheme.lower() == "bearer" and token.strip() else None


def web_actor(request: Request | None) -> Actor:
    """The signed-in account, or 401."""
    if request is None:
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "sign in")
    bearer = _bearer(request)
    token = bearer or request.cookies.get(ACCESS_COOKIE)
    account_id = accounts.authenticate(token) if token else None
    if account_id is None:
        raise HTTPException(
            status.HTTP_401_UNAUTHORIZED,
            "sign in",
            headers={"WWW-Authenticate": "Bearer"},
        )
    return Actor(
        owner_id=account_id,
        edition="web",
        authenticated_by="bearer" if bearer else "session",
    )


def csrf_guard(request: Request) -> None:
    """Reject a cookie-authenticated state change without a matching CSRF
    header. Runs before the actor is resolved."""
    if request.method in SAFE_METHODS or _bearer(request) is not None:
        return
    if request.cookies.get(ACCESS_COOKIE) is None:
        return  # not cookie-authenticated; web_actor will answer 401
    cookie = request.cookies.get(CSRF_COOKIE, "")
    header = request.headers.get(CSRF_HEADER, "")
    if not cookie or not hmac.compare_digest(cookie.encode(), header.encode()):
        raise HTTPException(status.HTTP_403_FORBIDDEN, "missing or wrong CSRF token")


def client_ip(request: Request) -> str | None:
    if load_auth().throttle.trust_forwarded_for:
        forwarded = request.headers.get("x-forwarded-for", "")
        if forwarded:
            return forwarded.split(",")[0].strip()
    return request.client.host if request.client else None


class RateLimiter:
    """A sliding one-minute window per key. In-process: one web dyno in V1;
    several dynos would share a store (phase 6)."""

    def __init__(self) -> None:
        self._hits: dict[str, deque[float]] = defaultdict(deque)
        self._lock = Lock()

    def allow(self, key: str, per_minute: int) -> bool:
        now = time.monotonic()
        with self._lock:
            hits = self._hits[key]
            while hits and now - hits[0] > 60:
                hits.popleft()
            if len(hits) >= per_minute:
                return False
            hits.append(now)
            return True

    def reset(self) -> None:
        with self._lock:
            self._hits.clear()


LIMITER = RateLimiter()


def limit(request: Request, bucket: str, per_minute: int, account: str | None) -> None:
    keys = [f"{bucket}:ip:{client_ip(request)}"]
    if account:
        keys.append(f"{bucket}:account:{account}")
    if not all(LIMITER.allow(key, per_minute) for key in keys):
        raise HTTPException(
            status.HTTP_429_TOO_MANY_REQUESTS,
            "too many requests; slow down",
            headers={"Retry-After": "60"},
        )
