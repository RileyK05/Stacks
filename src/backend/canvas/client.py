"""A read-only Canvas LMS REST client.

Read-only by construction: the client has no method that sends anything
but GET, so no code path can submit, post or change a student's Canvas
account, whatever scope the access token has. (A Canvas personal access
token can do everything its user can; the guarantee has to live here.)

Two ways to sign the requests: a personal access token, or the session
cookie of a Canvas sign-in window (`account.connect_session`), for schools
that turn tokens off. A session is read-only twice over: Canvas refuses any
change made with a session unless it carries the page's CSRF token, which
this client never sends.

The credential is sent only to the Canvas host. Pagination links and file
downloads that point elsewhere (Canvas serves files from a CDN through a
redirect) are followed without it.
"""

from __future__ import annotations

import json
import logging
import re
import tempfile
import time
from collections.abc import Iterator
from typing import IO, Any
from urllib.parse import urljoin, urlsplit

import httpx

logger = logging.getLogger(__name__)

_TIMEOUT = httpx.Timeout(30.0, connect=10.0)
_PAGE_SIZE = 100
_MAX_PAGES = 200
_MAX_REDIRECTS = 5
_RATE_LIMIT_RETRIES = 3
_NEXT_LINK = re.compile(r'<([^>]+)>\s*;\s*rel="next"')
_LOCALHOST = re.compile(r"^http://(localhost|127\.0\.0\.1)(:\d+)?$")


class CanvasError(RuntimeError):
    """Base for every failure talking to Canvas."""


class CanvasHostError(CanvasError):
    """The address is not a Canvas site Stacks will talk to."""


_TOKEN_REJECTED = (
    "Canvas rejected the access token. Create a new one in Canvas "
    "(Account → Settings → New access token) and connect again."
)
_SESSION_ENDED = "Your Canvas sign-in has ended. Sign in to Canvas again in Settings."
# Canvas puts this before JSON it answers to a browser session, so a page
# on another site cannot read it as a script.
_JSON_GUARD = "while(1);"


class CanvasAuthError(CanvasError):
    """Canvas rejected the credential: a token expired, revoked or
    mistyped, or a sign-in session that ended."""

    def __init__(self, message: str = _TOKEN_REJECTED) -> None:
        super().__init__(message)


class CanvasForbiddenError(CanvasError):
    """This account may not see the resource (a hidden Files tab, a locked
    page). The rest of the sync goes on without it."""


class CanvasUnavailableError(CanvasError):
    """Canvas could not be reached or failed; nothing was changed."""


class DownloadTooLargeError(CanvasError):
    def __init__(self, limit: int) -> None:
        super().__init__(f"larger than the {limit // (1024 * 1024)} MB upload limit")
        self.limit = limit


def normalize_host(text: str) -> str:
    """The Canvas site's origin from what a student pastes: a bare host,
    a URL, or a course page's address. HTTPS only; a token must not travel
    in the clear (plain http is allowed for localhost, for development)."""
    raw = (text or "").strip()
    if not raw:
        raise CanvasHostError("Enter your school's Canvas address.")
    if "://" not in raw:
        raw = f"https://{raw}"
    parts = urlsplit(raw)
    host = (parts.hostname or "").lower()
    if not host or " " in host or "." not in host and host != "localhost":
        raise CanvasHostError(f"{text.strip()!r} is not a web address.")
    origin = f"{parts.scheme.lower()}://{host}"
    if parts.port:
        origin += f":{parts.port}"
    if parts.scheme.lower() == "https" or _LOCALHOST.match(origin):
        return origin
    raise CanvasHostError("Canvas must be reached over https.")


def _origin(url: str) -> str:
    parts = urlsplit(url)
    origin = f"{parts.scheme.lower()}://{(parts.hostname or '').lower()}"
    return f"{origin}:{parts.port}" if parts.port else origin


def _next_page(response: httpx.Response) -> str | None:
    found = _NEXT_LINK.search(response.headers.get("link", ""))
    return found.group(1) if found else None


class CanvasClient:
    """GET requests against one Canvas site's REST API (`/api/v1`)."""

    def __init__(
        self,
        host: str,
        token: str | None = None,
        *,
        cookie: str | None = None,
        transport: httpx.BaseTransport | None = None,
        sleep: Any = time.sleep,
    ) -> None:
        if (token is None) == (cookie is None):
            raise ValueError("a Canvas client needs a token or a session cookie")
        self.host = normalize_host(host)
        self._credential = (
            {"Authorization": f"Bearer {token}"}
            if token is not None
            else {"Cookie": cookie or ""}
        )
        self._rejected = _TOKEN_REJECTED if token is not None else _SESSION_ENDED
        self._sleep = sleep
        self._http = httpx.Client(
            timeout=_TIMEOUT,
            follow_redirects=False,
            transport=transport,
            headers={"Accept": "application/json"},
        )

    def close(self) -> None:
        self._http.close()

    def __enter__(self) -> CanvasClient:
        return self

    def __exit__(self, *_: object) -> None:
        self.close()

    def _headers(self, url: str) -> dict[str, str]:
        if _origin(url) == self.host:
            return dict(self._credential)
        return {}

    def _request(self, url: str, params: Any = None) -> httpx.Response:
        for attempt in range(_RATE_LIMIT_RETRIES + 1):
            try:
                response = self._http.get(
                    url, params=params, headers=self._headers(url)
                )
            except httpx.HTTPError as err:
                raise CanvasUnavailableError(
                    f"Could not reach {self.host}: {err.__class__.__name__}."
                ) from err
            if (
                response.status_code == 403
                and "rate limit" in response.text.casefold()
                and attempt < _RATE_LIMIT_RETRIES
            ):
                self._sleep(2.0 * (attempt + 1))
                continue
            return self._checked(response)
        raise AssertionError("unreachable")

    def _checked(self, response: httpx.Response) -> httpx.Response:
        code = response.status_code
        if code < 300:
            return response
        if 300 <= code < 400:
            return response
        # Canvas marks a bad token with WWW-Authenticate, and a request
        # with no signed-in user with status "unauthenticated"; any other
        # 401 means this user may not see the resource.
        if code == 401 and (
            "www-authenticate" in response.headers or _unauthenticated(response)
        ):
            raise CanvasAuthError(self._rejected)
        if code in (401, 403, 404):
            raise CanvasForbiddenError(
                f"Canvas returned {code} for {response.url.path}"
            )
        raise CanvasUnavailableError(f"Canvas returned {code} for {response.url.path}")

    def _api(self, path: str) -> str:
        return f"{self.host}/api/v1/{path.lstrip('/')}"

    def _json(self, response: httpx.Response, path: str) -> Any:
        if response.is_redirect:
            # An API request sent to the sign-in page: the session ended.
            if "/login" in response.headers.get("location", ""):
                raise CanvasAuthError(self._rejected)
            raise CanvasUnavailableError(f"Canvas redirected {path} unexpectedly")
        return _parse(response)

    def get(self, path: str, params: Any = None) -> Any:
        """One API object."""
        return self._json(self._request(self._api(path), params), path)

    def paginate(self, path: str, params: Any = None) -> Iterator[Any]:
        """Every item of a list endpoint, following Canvas's Link headers.
        A next link off the Canvas host is not followed."""
        query: list[tuple[str, Any]] = list(
            params.items() if isinstance(params, dict) else params or []
        )
        query.append(("per_page", _PAGE_SIZE))
        url: str | None = self._api(path)
        page_params: Any = query
        pages = 0
        while url is not None and pages < _MAX_PAGES:
            response = self._request(url, page_params)
            body = self._json(response, path)
            if not isinstance(body, list):
                raise CanvasUnavailableError(f"Canvas returned no list for {path}")
            yield from body
            pages += 1
            url = _next_page(response)
            page_params = None
            if url is not None and _origin(url) != self.host:
                logger.warning("ignoring a Canvas next link off %s", self.host)
                url = None

    def download(self, url: str, *, max_bytes: int) -> IO[bytes]:
        """A file's bytes in a temporary file, rewound. Redirects are
        followed by hand so the token is sent only to the Canvas host."""
        current = url
        for _ in range(_MAX_REDIRECTS + 1):
            try:
                with self._http.stream(
                    "GET", current, headers=self._headers(current)
                ) as response:
                    if response.is_redirect:
                        location = response.headers.get("location")
                        if not location:
                            raise CanvasUnavailableError(
                                "a download redirect had no target"
                            )
                        current = urljoin(current, location)
                        continue
                    self._checked(response)
                    return _spool(response, max_bytes)
            except httpx.HTTPError as err:
                raise CanvasUnavailableError(
                    f"A download from {self.host} failed: {err.__class__.__name__}."
                ) from err
        raise CanvasUnavailableError("a download redirected too many times")


def _parse(response: httpx.Response) -> Any:
    text = response.text
    if text.startswith(_JSON_GUARD):
        text = text[len(_JSON_GUARD) :]
    try:
        return json.loads(text)
    except ValueError as err:
        raise CanvasUnavailableError(
            f"Canvas answered {response.url.path} with something other than JSON"
        ) from err


def _unauthenticated(response: httpx.Response) -> bool:
    try:
        body = _parse(response)
    except CanvasUnavailableError:
        return False
    return isinstance(body, dict) and body.get("status") == "unauthenticated"


def _spool(response: httpx.Response, max_bytes: int) -> IO[bytes]:
    declared = response.headers.get("content-length")
    if declared and declared.isdigit() and int(declared) > max_bytes:
        raise DownloadTooLargeError(max_bytes)
    # Returned open: the caller reads and closes it.
    handle = tempfile.SpooledTemporaryFile(max_size=8 * 1024 * 1024)  # noqa: SIM115
    received = 0
    try:
        for chunk in response.iter_bytes():
            received += len(chunk)
            if received > max_bytes:
                raise DownloadTooLargeError(max_bytes)
            handle.write(chunk)
    except BaseException:
        handle.close()
        raise
    handle.seek(0)
    return handle
