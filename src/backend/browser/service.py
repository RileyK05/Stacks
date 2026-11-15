"""Collaborative browser service for human-driven browsing and bounded computer-use."""

from __future__ import annotations

import ipaddress
import json
import re
import socket
from io import BytesIO
from pathlib import PurePosixPath
from typing import Literal, get_args
from urllib.parse import quote_plus, unquote, urljoin, urlsplit
from uuid import UUID

import httpx
from pydantic import BaseModel, Field, ValidationError
from src.backend.api.sources import SourceUploadView
from src.backend.canvas.html_text import MarkdownParser
from src.backend.common import generation, provider, sources_repo, work_repo
from src.backend.common.db import connection
from src.backend.common.prompt_registry import (
    grounded_prompt,
    load_prompt,
    strip_fence_echo,
)
from src.backend.common.schemas.base import SourceType
from src.backend.common.schemas.work import (
    DocumentInput,
    DocumentUpdate,
    Purpose,
    WorkCreate,
    WorkSession,
)
from src.backend.ingest import worker as worker_module
from src.backend.ingest.extract import INGESTABLE_MIME_TYPES, resolve_mime_type
from src.backend.retrieval.funnel import STOPWORDS
from src.backend.tutor.compose import parse_json_object
from src.backend.tutor.office import is_graded_request

MAX_PAGE_CHARS = 24_000
MAX_ELEMENTS = 60
MAX_FETCH_BYTES = 8 * 1024 * 1024
MAX_REDIRECTS = 5
_EXCERPT_CHARS = 4_000
_EXCERPT_WINDOW_CHARS = 1_000
_BROWSER_HISTORY_STEPS = 4
_FETCH_TIMEOUT = httpx.Timeout(20.0, connect=8.0)

BrowserActionType = Literal[
    "navigate",
    "click",
    "type",
    "scroll",
    "highlight",
    "clip_source",
    "hand_off",
    "done",
]

_NATIVE_ONLY_ACTIONS = frozenset({"type", "scroll"})


def _action_schema(*, native_actions: bool) -> dict[str, object]:
    actions = [
        action
        for action in get_args(BrowserActionType)
        if native_actions or action not in _NATIVE_ONLY_ACTIONS
    ]
    fields = {
        "action": {"type": "string", "enum": actions},
        "target_id": {"type": ["integer", "null"]},
        "value": {"type": "string"},
        "message": {"type": "string"},
        "finish": {"type": "boolean"},
    }
    return {
        "type": "object",
        "properties": fields,
        "required": list(fields),
        "additionalProperties": False,
    }


_BROWSER_ACTION_SCHEMA = _action_schema(native_actions=True)
_PREVIEW_ACTION_SCHEMA = _action_schema(native_actions=False)

_SKIP_TAGS = frozenset({"script", "style", "noscript", "svg", "template"})
_FORBIDDEN_HOSTS = frozenset(
    {"localhost", "localhost.localdomain", "metadata.google.internal"}
)
_WHITESPACE = re.compile(r"\s+")
_WORD = re.compile(r"[^\W_]+")
_SLUG_BAD = re.compile(r"[^a-zA-Z0-9._-]+")
_SUBMIT_GRADED_LABEL = re.compile(
    r"\b(?:submit\s+(?:quiz|exam|test|assignment|answers?|attempt|work|for\s+grading)"
    r"|finish\s+attempt|turn\s+in\s+(?:assignment|quiz|exam|work)"
    r"|hand\s+in|grade\s+now)\b",
    re.IGNORECASE,
)
_SUBMIT_GENERIC = re.compile(r"\b(?:submit|finish|turn in)\b", re.IGNORECASE)
_GRADED_URL = re.compile(
    r"(?:/quizzes/[^/]+/(?:take|questions)|/assignments/[^/]+/submissions"
    r"|gradescope\.com/courses/[^/]+/assignments|instructure\.com/.*/quizzes/)",
    re.IGNORECASE,
)
_GRADED_TEXT = re.compile(
    r"\b(?:timed\s+(?:quiz|exam)|time\s+remaining|finish\s+attempt"
    r"|submit\s+quiz|submit\s+exam|submit\s+assignment|honor\s+pledge)\b",
    re.IGNORECASE,
)
_LOGIN_TITLE_OR_URL = re.compile(
    r"(?:/login|/signin|/auth/|duosecurity|shibboleth|\bsign\s*in\b|\blog\s*in\b)",
    re.IGNORECASE,
)
_DIRECT_CLIP = re.compile(
    r"(?:please\s+)?(?:clip|save|import)\s+(?:this|(?:the\s+)?current)\s+"
    r"(?:web\s?page|page|pdf|(?:course\s+)?reading|article|document)"
    r"(?:\s+(?:to|into|in)\s+(?:stacks|my course|(?:my\s+)?course sources))?[.!]?",
    re.IGNORECASE,
)
_DIRECT_SCROLL = re.compile(
    r"(?:please\s+)?scroll(?:\s+(?:up|down))?"
    r"(?:\s+on\s+(?:this|the current)\s+(?:web\s*)?page)?[.!]?",
    re.IGNORECASE,
)


class BrowserUrlError(ValueError):
    """The target address is not an allowed web URL."""


class BrowserFetchError(RuntimeError):
    """Fetching a remote webpage or document failed."""


class BrowserElement(BaseModel):
    id: int = Field(ge=1)
    tag: Literal["a", "button", "input", "textarea", "select"]
    label: str = Field(max_length=240)
    href: str | None = Field(default=None, max_length=2000)
    input_type: str | None = Field(default=None, max_length=60)
    selector: str = Field(default="", max_length=400)
    is_submit_or_graded: bool = False


class BrowserSnapshot(BaseModel):
    url: str = Field(min_length=1, max_length=2000)
    title: str = Field(default="", max_length=500)
    text: str = Field(default="", max_length=200_000)
    selection: str = Field(default="", max_length=10_000)
    elements: list[BrowserElement] = Field(
        default_factory=list, max_length=MAX_ELEMENTS
    )
    content_type: str = Field(default="text/html", max_length=120)
    is_pdf: bool = False
    needs_login: bool = False
    is_graded_page: bool = False
    graded_reason: str | None = Field(default=None, max_length=300)


class BrowserInspectRequest(BaseModel):
    url: str = Field(min_length=1, max_length=2000)
    cookie: str | None = Field(default=None, max_length=16_384)
    selection: str = Field(default="", max_length=10_000)
    dom_title: str | None = Field(default=None, max_length=500)
    dom_text: str | None = Field(default=None, max_length=200_000)
    dom_elements: list[BrowserElement] | None = Field(
        default=None, max_length=MAX_ELEMENTS
    )


class BrowserClipRequest(BaseModel):
    url: str = Field(min_length=1, max_length=2000)
    cookie: str | None = Field(default=None, max_length=16_384)
    title: str | None = Field(default=None, max_length=500)
    text: str | None = Field(default=None, max_length=200_000)
    source_type: SourceType = SourceType.NOTES


class BrowserConnectWorkRequest(BaseModel):
    session_id: UUID | None = None
    expected_revision: int | None = Field(default=None, ge=0)
    title: str = Field(default="", max_length=300)
    purpose: Purpose = "reference"
    snapshot: BrowserSnapshot


class BrowserHistoryEntry(BaseModel):
    action: BrowserActionType
    target_id: int | None = Field(default=None, ge=1)
    value: str = Field(default="", max_length=1000)
    reason: str = Field(default="", max_length=500)


class BrowserStepRequest(BaseModel):
    goal: str = Field(min_length=1, max_length=2000)
    snapshot: BrowserSnapshot
    history: list[BrowserHistoryEntry] = Field(default_factory=list, max_length=20)
    user_took_over: bool = False
    cookie: str | None = Field(default=None, max_length=16_384)
    native_actions: bool = True


class BrowserAgentModelOutput(BaseModel):
    action: BrowserActionType
    target_id: int | None = Field(default=None, ge=1)
    value: str = Field(default="", max_length=1000)
    reason: str = Field(default="", max_length=500)
    message: str = Field(default="", max_length=1000)
    finish: bool = False


class BrowserStepResponse(BaseModel):
    action: BrowserActionType
    target_id: int | None = None
    target_selector: str | None = None
    target_href: str | None = None
    value: str = ""
    reason: str
    message: str
    mode: Literal["driving", "handed_off", "done", "refused"]
    snapshot: BrowserSnapshot | None = None
    clipped_source: SourceUploadView | None = None


def _native_action_handoff() -> BrowserStepResponse:
    return BrowserStepResponse(
        action="hand_off",
        reason="This action needs the native browser window.",
        message="Open the browser window to continue with this action.",
        mode="handed_off",
    )


def _goal_excerpt(text: str, goal: str) -> str:
    if len(text) <= _EXCERPT_CHARS:
        return text
    terms = set(_WORD.findall(goal.casefold())).difference(STOPWORDS)
    if not terms:
        return text[:_EXCERPT_CHARS]

    width = _EXCERPT_WINDOW_CHARS
    offsets = range(width, len(text), width)

    def relevance(offset: int) -> int:
        return len(
            terms.intersection(_WORD.findall(text[offset : offset + width].casefold()))
        )

    window_count = _EXCERPT_CHARS // width
    best = sorted(offsets, key=relevance, reverse=True)[: window_count - 1]
    parts = [text[:width]]
    previous_end = width
    for offset in sorted(best):
        if offset != previous_end:
            parts.append("\n…\n")
        parts.append(text[offset : offset + width])
        previous_end = offset + width
    if previous_end < len(text):
        parts.append("\n…")
    return "".join(parts)


def _url_hint(url: str, *, relative_to: str | None = None) -> str:
    try:
        parts = urlsplit(url)
        host = parts.hostname or ""
        base = urlsplit(relative_to).hostname if relative_to else None
    except ValueError:
        return ""
    prefix = host if host != base else ""
    fragment = f"#{parts.fragment}" if parts.fragment else ""
    return f"{prefix}{parts.path or '/'}{fragment}"


def _planner_material(request: BrowserStepRequest) -> str:
    snapshot = request.snapshot
    controls: list[list[int | str]] = []
    for element in snapshot.elements:
        if element.is_submit_or_graded or (
            not request.native_actions and not element.href
        ):
            continue
        kind = (
            f"{element.tag}:{element.input_type}" if element.input_type else element.tag
        )
        label = element.label
        row: list[int | str] = [element.id, kind, label[:140]]
        if element.href:
            hint = _url_hint(element.href, relative_to=snapshot.url)
            if label == element.href:
                row[2] = hint[:140]
            elif hint and hint != label:
                row.append(hint[:96])
        controls.append(row)

    page: dict[str, object] = {
        "url": _url_hint(snapshot.url),
        "title": snapshot.title,
        "text": _goal_excerpt(snapshot.text, request.goal),
        "controls": controls,
    }
    if snapshot.is_pdf:
        page["pdf"] = True
    if snapshot.is_graded_page:
        page["graded"] = snapshot.graded_reason or True
    if snapshot.selection:
        page["selection"] = snapshot.selection[:1_000]
    material: dict[str, object] = {"goal": request.goal}
    if not request.native_actions:
        material["preview_only"] = True
    material["page"] = page
    if request.history:
        material["recent"] = [
            [
                step.action,
                step.target_id,
                step.value[:120] if step.action != "type" else "",
            ]
            for step in request.history[-_BROWSER_HISTORY_STEPS:]
        ]
    return json.dumps(material, ensure_ascii=False, separators=(",", ":"))


def _is_forbidden_ip(raw_host: str) -> bool:
    host = raw_host.strip("[]")
    try:
        ip = ipaddress.ip_address(host)
    except ValueError:
        return False
    return (
        ip.is_private
        or ip.is_loopback
        or ip.is_link_local
        or ip.is_reserved
        or ip.is_multicast
        or ip.is_unspecified
    )


def _validate_public_url(url: str) -> str:
    try:
        parts = urlsplit(url)
        host = (parts.hostname or "").lower()
        port = parts.port
    except ValueError as err:
        raise BrowserUrlError("The web address has an invalid host or port.") from err
    scheme = parts.scheme.lower()
    if scheme not in {"http", "https"}:
        raise BrowserUrlError("Only http:// and https:// web addresses are supported.")
    if not host:
        raise BrowserUrlError("Web address is missing a host name.")
    if port == 0:
        raise BrowserUrlError("The web address has an invalid port.")
    if (
        host in _FORBIDDEN_HOSTS
        or host.endswith((".local", ".internal", ".localhost"))
        or _is_forbidden_ip(host)
    ):
        raise BrowserUrlError("Local network and metadata addresses cannot be fetched.")
    return url


def _resolve_page_link(base_url: str, raw_href: str) -> str | None:
    if not raw_href.strip():
        return None
    try:
        return _validate_public_url(urljoin(base_url, raw_href.strip()))
    except ValueError:
        return None


def _verify_dns_public(url: str) -> None:
    parts = urlsplit(url)
    host = (parts.hostname or "").strip("[]")
    port = parts.port or (443 if parts.scheme.lower() == "https" else 80)
    try:
        infos = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)
    except socket.gaierror as err:
        raise BrowserFetchError(f"Could not resolve {host}: {err}") from err
    for info in infos:
        addr = str(info[4][0])
        if _is_forbidden_ip(addr):
            raise BrowserUrlError(
                "Target host resolved to a private or loopback network address."
            )


def normalize_browser_url(raw: str) -> str:
    """Normalize a typed URL or search query into a safe http(s) URL."""
    cleaned = (raw or "").strip()
    if not cleaned:
        raise BrowserUrlError("Enter a web address or search query.")
    if re.match(r"^(?:file|javascript|data|vbscript|about):", cleaned, re.IGNORECASE):
        raise BrowserUrlError("Only http:// and https:// web addresses are supported.")
    if "://" not in cleaned:
        first_segment = cleaned.split("/", 1)[0]
        looks_like_host = " " not in cleaned and (
            "." in first_segment or cleaned.lower().startswith("localhost")
        )
        if not looks_like_host:
            return f"https://html.duckduckgo.com/html/?q={quote_plus(cleaned)}"
        cleaned = f"https://{cleaned}"
    return _validate_public_url(cleaned)


def _origin(url: str) -> str:
    parts = urlsplit(url)
    origin = f"{parts.scheme.lower()}://{(parts.hostname or '').lower()}"
    return f"{origin}:{parts.port}" if parts.port else origin


def _escape_css_attr(value: str) -> str:
    return value.replace("\\", "\\\\").replace('"', '\\"')


def _build_selector(tag: str, attrs: dict[str, str | None], element_id: int) -> str:
    dom_id = attrs.get("id")
    if dom_id and dom_id.strip():
        return f'[id="{_escape_css_attr(dom_id.strip())}"]'
    href = attrs.get("href")
    if tag == "a" and href and href.strip():
        return f'a[href="{_escape_css_attr(href.strip())}"]'
    name = attrs.get("name")
    if name and name.strip():
        return f'{tag}[name="{_escape_css_attr(name.strip())}"]'
    return f'{tag}[data-stacks-id="{element_id}"]'


def _is_graded_page_signals(
    url: str, title: str, text: str, elements: list[BrowserElement]
) -> tuple[bool, str | None]:
    if _GRADED_URL.search(url):
        return True, "Active quiz, exam, or graded submission page detected."
    if any(element.is_submit_or_graded for element in elements):
        return True, "Graded submission controls detected on this page."
    if _GRADED_TEXT.search(f"{title}\n{text[:3000]}"):
        return True, "Timed or graded assessment indicators detected."
    return False, None


class _PageParser(MarkdownParser):
    def __init__(self, base_url: str) -> None:
        super().__init__()
        self.base_url = base_url
        self.title_parts: list[str] = []
        self.elements: list[BrowserElement] = []
        self.has_password_input = False
        self._in_title = False
        self._skip_depth = 0
        self._active_tag: Literal["a", "button"] | None = None
        self._active_attrs: dict[str, str | None] = {}
        self._active_label: list[str] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        super().handle_starttag(tag, attrs)
        if tag in _SKIP_TAGS:
            self._skip_depth += 1
            return
        if self._skip_depth > 0:
            return
        if tag == "title":
            self._in_title = True
            return
        if tag == "input":
            attr_map = dict(attrs)
            input_type = (attr_map.get("type") or "text").lower()
            if input_type == "password":
                self.has_password_input = True
            if input_type == "hidden" or len(self.elements) >= MAX_ELEMENTS:
                return
            label = (
                attr_map.get("aria-label")
                or attr_map.get("placeholder")
                or attr_map.get("value")
                or attr_map.get("title")
                or attr_map.get("name")
                or input_type
            )
            self._add_element("input", label, attr_map, input_type=input_type)
            return
        if tag in ("textarea", "select"):
            if len(self.elements) >= MAX_ELEMENTS:
                return
            attr_map = dict(attrs)
            label = (
                attr_map.get("aria-label")
                or attr_map.get("placeholder")
                or attr_map.get("title")
                or attr_map.get("name")
                or tag
            )
            self._add_element(
                "textarea" if tag == "textarea" else "select", label, attr_map
            )
            return
        if tag in ("a", "button") and len(self.elements) < MAX_ELEMENTS:
            self._active_tag = "a" if tag == "a" else "button"
            self._active_attrs = dict(attrs)
            self._active_label = []

    def handle_endtag(self, tag: str) -> None:
        super().handle_endtag(tag)
        if tag in _SKIP_TAGS:
            self._skip_depth = max(0, self._skip_depth - 1)
            return
        if self._skip_depth > 0:
            return
        if tag == "title":
            self._in_title = False
            return
        if self._active_tag == tag and len(self.elements) < MAX_ELEMENTS:
            label = _WHITESPACE.sub(" ", "".join(self._active_label)).strip()
            if not label:
                label = (
                    self._active_attrs.get("aria-label")
                    or self._active_attrs.get("title")
                    or self._active_attrs.get("name")
                    or self._active_attrs.get("href")
                    or tag
                )
            raw_href = self._active_attrs.get("href")
            href: str | None = None
            if tag == "a" and raw_href:
                href = _resolve_page_link(self.base_url, raw_href)
            if self._active_tag is not None and (tag != "a" or href is not None):
                self._add_element(
                    self._active_tag,
                    label,
                    self._active_attrs,
                    href=href,
                    input_type=self._active_attrs.get("type"),
                )
        if self._active_tag == tag:
            self._active_tag = None
            self._active_attrs = {}
            self._active_label = []

    def handle_data(self, data: str) -> None:
        super().handle_data(data)
        if self._skip_depth > 0:
            return
        if self._in_title:
            self.title_parts.append(data)
        if self._active_tag is not None:
            self._active_label.append(data)

    def _add_element(
        self,
        tag: Literal["a", "button", "input", "textarea", "select"],
        raw_label: str,
        attrs: dict[str, str | None],
        *,
        href: str | None = None,
        input_type: str | None = None,
    ) -> None:
        label = _WHITESPACE.sub(" ", raw_label).strip()
        if not label:
            return
        element_id = len(self.elements) + 1
        meta_text = " ".join(
            part
            for part in (
                label,
                attrs.get("id"),
                attrs.get("name"),
                attrs.get("data-action"),
            )
            if part
        )
        is_graded_ctrl = bool(_SUBMIT_GRADED_LABEL.search(meta_text)) or (
            tag in {"button", "input"}
            and bool(_SUBMIT_GENERIC.search(meta_text))
            and bool(_GRADED_URL.search(self.base_url))
        )
        self.elements.append(
            BrowserElement(
                id=element_id,
                tag=tag,
                label=label[:240],
                href=href[:2000] if href else None,
                input_type=input_type[:60] if input_type else None,
                selector=_build_selector(tag, attrs, element_id)[:400],
                is_submit_or_graded=is_graded_ctrl,
            )
        )


def parse_browser_html(html: str, url: str) -> BrowserSnapshot:
    """Convert raw HTML into a structured Markdown + interactive-element snapshot."""
    parser = _PageParser(url)
    parser.feed(html or "")
    parser.close()
    title = _WHITESPACE.sub(" ", "".join(parser.title_parts)).strip()
    body = parser.markdown()
    markdown = f"{body}\n" if body else ""
    if len(markdown) > MAX_PAGE_CHARS:
        markdown = markdown[:MAX_PAGE_CHARS].rsplit("\n", 1)[0] + "\n…"
    needs_login = parser.has_password_input or (
        bool(_LOGIN_TITLE_OR_URL.search(url) or _LOGIN_TITLE_OR_URL.search(title))
        and len(markdown) < 2500
    )
    is_graded, graded_reason = _is_graded_page_signals(
        url, title, markdown, parser.elements
    )
    return BrowserSnapshot(
        url=url,
        title=title[:500] or urlsplit(url).netloc,
        text=markdown,
        elements=parser.elements,
        content_type="text/html",
        is_pdf=False,
        needs_login=needs_login,
        is_graded_page=is_graded,
        graded_reason=graded_reason,
    )


def _derive_filename(url: str, title: str | None, *, is_pdf: bool) -> str:
    ext = ".pdf" if is_pdf else ".md"
    path_name = unquote(PurePosixPath(urlsplit(url).path).name)
    if is_pdf and path_name.lower().endswith(".pdf") and len(path_name) > 4:
        candidate = path_name
    elif title and title.strip():
        candidate = f"{title.strip()}{ext}"
    elif path_name and path_name != "/":
        candidate = f"{path_name}{ext}" if not path_name.endswith(ext) else path_name
    else:
        host = urlsplit(url).netloc or "webpage"
        candidate = f"{host}{ext}"
    cleaned = _SLUG_BAD.sub("-", candidate).strip(".-")
    if not cleaned:
        cleaned = f"clipped-page{ext}"
    if not cleaned.lower().endswith(ext):
        cleaned = f"{cleaned}{ext}"
    return cleaned[:160]


class BrowserService:
    """Fetches, parses, clips, connects, and collaboratively drives web pages."""

    def __init__(self, *, transport: httpx.BaseTransport | None = None) -> None:
        self._transport = transport

    def _fetch(self, url: str, *, cookie: str | None = None) -> tuple[str, str, bytes]:
        current_url = normalize_browser_url(url)
        initial_origin = _origin(current_url)
        with httpx.Client(
            timeout=_FETCH_TIMEOUT,
            follow_redirects=False,
            transport=self._transport,
            headers={
                "User-Agent": (
                    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) StacksBrowser/1.0"
                ),
                "Accept": "text/html,application/xhtml+xml,application/pdf,*/*;q=0.8",
            },
        ) as client:
            for redirects in range(MAX_REDIRECTS + 1):
                if self._transport is None:
                    _verify_dns_public(current_url)
                headers: dict[str, str] = {}
                if cookie and _origin(current_url) == initial_origin:
                    headers["Cookie"] = cookie
                try:
                    with client.stream("GET", current_url, headers=headers) as response:
                        location = response.headers.get("location")
                        if response.has_redirect_location and location:
                            if redirects == MAX_REDIRECTS:
                                raise BrowserFetchError("Too many webpage redirects.")
                            try:
                                target = urljoin(current_url, location)
                            except ValueError as err:
                                raise BrowserFetchError(
                                    "The page returned an invalid redirect address."
                                ) from err
                            current_url = _validate_public_url(target)
                            continue
                        if response.status_code >= 400:
                            raise BrowserFetchError(
                                f"Page returned HTTP {response.status_code} "
                                f"for {current_url}."
                            )
                        content_type = (
                            response.headers.get("content-type", "text/html")
                            .split(";", 1)[0]
                            .strip()
                            .lower()
                        )
                        body = BytesIO()
                        for chunk in response.iter_bytes(chunk_size=64 * 1024):
                            if body.tell() + len(chunk) > MAX_FETCH_BYTES:
                                raise BrowserFetchError(
                                    "Remote document exceeds the 8 MB limit."
                                )
                            body.write(chunk)
                        return current_url, content_type[:120], body.getvalue()
                except (httpx.HTTPError, httpx.InvalidURL) as err:
                    raise BrowserFetchError(
                        f"Could not reach {current_url}: {err}"
                    ) from err
        raise BrowserFetchError("Too many webpage redirects.")

    def inspect(self, request: BrowserInspectRequest) -> BrowserSnapshot:
        target_url = normalize_browser_url(request.url)
        if request.dom_text is not None and request.dom_text.strip():
            title = (request.dom_title or "").strip()[:500] or urlsplit(
                target_url
            ).netloc
            text = request.dom_text.strip()[:MAX_PAGE_CHARS]
            elements = (request.dom_elements or [])[:MAX_ELEMENTS]
            is_graded, graded_reason = _is_graded_page_signals(
                target_url, title, text, elements
            )
            return BrowserSnapshot(
                url=target_url,
                title=title,
                text=text,
                selection=request.selection.strip(),
                elements=elements,
                content_type="text/html",
                is_pdf=False,
                needs_login=bool(_LOGIN_TITLE_OR_URL.search(target_url)),
                is_graded_page=is_graded,
                graded_reason=graded_reason,
            )

        final_url, content_type, raw = self._fetch(target_url, cookie=request.cookie)
        is_pdf = content_type == "application/pdf" or raw.startswith(b"%PDF-")
        if is_pdf:
            title = _derive_filename(final_url, None, is_pdf=True)
            return BrowserSnapshot(
                url=final_url,
                title=title,
                text=(
                    f"PDF document open at {final_url} ({len(raw):,} bytes).\n\n"
                    "Click **Clip to Course Sources** to import this PDF into Stacks "
                    "for full page-by-page indexing and citation."
                ),
                selection=request.selection.strip(),
                elements=[],
                content_type="application/pdf",
                is_pdf=True,
                needs_login=False,
                is_graded_page=False,
                graded_reason=None,
            )

        decoded = raw.decode("utf-8", errors="replace")
        if "html" not in content_type and not decoded.lstrip().startswith("<"):
            text = decoded[:MAX_PAGE_CHARS]
            return BrowserSnapshot(
                url=final_url,
                title=urlsplit(final_url).netloc or final_url,
                text=text,
                selection=request.selection.strip(),
                elements=[],
                content_type=content_type or "text/plain",
                is_pdf=False,
            )
        snapshot = parse_browser_html(decoded, final_url)
        if request.selection.strip():
            return snapshot.model_copy(update={"selection": request.selection.strip()})
        return snapshot

    def clip_to_sources(
        self, course_id: UUID, request: BrowserClipRequest
    ) -> SourceUploadView:
        target_url = normalize_browser_url(request.url)
        title = (request.title or "").strip()
        is_pdf = urlsplit(target_url).path.lower().endswith(".pdf")

        if request.text and request.text.strip() and not is_pdf:
            heading = title or target_url
            markdown = (
                f"# {heading}\n\nSource: {target_url}\n\n{request.text.strip()}\n"
            )
            payload_bytes = markdown.encode("utf-8")
            filename = _derive_filename(target_url, heading, is_pdf=False)
            mime_type = "text/markdown"
        else:
            final_url, content_type, raw = self._fetch(
                target_url, cookie=request.cookie
            )
            is_pdf = content_type == "application/pdf" or raw.startswith(b"%PDF-")
            if is_pdf:
                payload_bytes = raw
                filename = _derive_filename(final_url, title or None, is_pdf=True)
                mime_type = "application/pdf"
            else:
                decoded = raw.decode("utf-8", errors="replace")
                is_html = "html" in content_type or decoded.lstrip().startswith("<")
                snapshot = (
                    parse_browser_html(decoded, final_url)
                    if is_html
                    else BrowserSnapshot(
                        url=final_url, title=title or final_url, text=decoded
                    )
                )
                heading = title or snapshot.title or final_url
                body = snapshot.text.strip() or "(No extractable text on page.)"
                markdown = f"# {heading}\n\nSource: {final_url}\n\n{body}\n"
                payload_bytes = markdown.encode("utf-8")
                filename = _derive_filename(final_url, heading, is_pdf=False)
                mime_type = resolve_mime_type(filename, "text/markdown")

        if mime_type not in INGESTABLE_MIME_TYPES:
            mime_type = "text/markdown"

        stored = sources_repo.upload_source(
            course_id,
            filename=filename,
            mime_type=mime_type,
            source_type=request.source_type,
            stream=BytesIO(payload_bytes),
        )
        worker_module.wakeup()
        return SourceUploadView.model_validate(stored, from_attributes=True)

    def connect_work(
        self, course_id: UUID, request: BrowserConnectWorkRequest
    ) -> WorkSession:
        snapshot = request.snapshot
        raw_title = request.title.strip() or snapshot.title.strip() or snapshot.url
        doc_title = raw_title[:300]
        parts = [f"# {doc_title}", f"URL: {snapshot.url}"]
        if snapshot.selection.strip():
            parts.append(f"## Highlighted passage\n\n{snapshot.selection.strip()}")
        if snapshot.text.strip():
            parts.append(f"## Page content\n\n{snapshot.text.strip()}")
        content = "\n\n".join(parts)[:290_000]
        warnings: list[str] = []
        if snapshot.is_graded_page and snapshot.graded_reason:
            warnings.append(snapshot.graded_reason)
        doc_input = DocumentInput(
            title=doc_title,
            text=content,
            origin="browser",
            external_id=snapshot.url[:2000],
            coverage="partial",
            warnings=warnings,
        )
        with connection() as conn:
            if request.session_id is None:
                created = work_repo.create(
                    conn,
                    course_id,
                    WorkCreate(title=doc_title, purpose=request.purpose),
                )
                updated = work_repo.update_document(
                    conn,
                    course_id,
                    created.session_id,
                    DocumentUpdate(
                        **doc_input.model_dump(), expected_revision=created.revision
                    ),
                )
            else:
                expected = request.expected_revision
                if expected is None:
                    expected = work_repo.session(
                        conn, course_id, request.session_id
                    ).revision
                updated = work_repo.update_document(
                    conn,
                    course_id,
                    request.session_id,
                    DocumentUpdate(
                        **doc_input.model_dump(), expected_revision=expected
                    ),
                )
            conn.commit()
            return updated

    def step(self, course_id: UUID, request: BrowserStepRequest) -> BrowserStepResponse:
        if request.user_took_over:
            return BrowserStepResponse(
                action="hand_off",
                reason="Human takeover requested.",
                message=(
                    "Paused — you have control of the browser. "
                    "Click Resume whenever you're ready."
                ),
                mode="handed_off",
            )
        if is_graded_request(request.goal, ""):
            return BrowserStepResponse(
                action="hand_off",
                reason=(
                    "Graded assessments cannot be completed or submitted automatically."
                ),
                message=(
                    "Academic integrity guardrail: I can help you review concepts, "
                    "but I cannot answer or submit graded work."
                ),
                mode="refused",
            )
        if request.snapshot.needs_login:
            return BrowserStepResponse(
                action="hand_off",
                reason="Sign-in required on this webpage.",
                message=(
                    "Please sign in inside the browser window, "
                    "then click Sync & Resume so we can continue together."
                ),
                mode="handed_off",
            )

        goal = request.goal.strip()
        if not request.native_actions and _DIRECT_SCROLL.fullmatch(goal):
            return _native_action_handoff()
        if _DIRECT_CLIP.fullmatch(goal):
            return self._apply_decision(
                course_id,
                request,
                BrowserAgentModelOutput(
                    action="clip_source",
                    message="Saved the page to your course sources.",
                    finish=True,
                ),
            )

        prompt = grounded_prompt(
            load_prompt("browser_agent"), _planner_material(request)
        )
        with generation.operation():
            try:
                generated = provider.generate(
                    "browser_agent",
                    prompt,
                    course_id=course_id,
                    response_schema=(
                        _BROWSER_ACTION_SCHEMA
                        if request.native_actions
                        else _PREVIEW_ACTION_SCHEMA
                    ),
                )
            except provider.ProviderRequestRejectedError:
                generated = provider.generate(
                    "browser_agent", prompt, course_id=course_id
                )

        raw_text = strip_fence_echo(generated.text)
        parsed = parse_json_object(raw_text)
        if parsed is None:
            return BrowserStepResponse(
                action="hand_off",
                reason="Could not parse the browser step response cleanly.",
                message=(
                    "I couldn't choose a clear next browser action — "
                    "handing control back to you."
                ),
                mode="handed_off",
            )
        try:
            decision = BrowserAgentModelOutput.model_validate(parsed)
        except ValidationError:
            return BrowserStepResponse(
                action="hand_off",
                reason="Browser step output did not match the expected action format.",
                message=(
                    "I wasn't sure which step to take next — "
                    "handing control back to you."
                ),
                mode="handed_off",
            )

        return self._apply_decision(course_id, request, decision)

    def _apply_decision(
        self,
        course_id: UUID,
        request: BrowserStepRequest,
        decision: BrowserAgentModelOutput,
    ) -> BrowserStepResponse:
        by_id = {element.id: element for element in request.snapshot.elements}
        target: BrowserElement | None = None
        if decision.action in {"click", "type"}:
            if decision.target_id is None or decision.target_id not in by_id:
                return BrowserStepResponse(
                    action="hand_off",
                    reason="Requested element is no longer visible on the page.",
                    message=(
                        "That target element isn't visible right now — "
                        "handing control to you."
                    ),
                    mode="handed_off",
                )
            target = by_id[decision.target_id]
            if target.is_submit_or_graded or (
                request.snapshot.is_graded_page and decision.action == "type"
            ):
                return BrowserStepResponse(
                    action="hand_off",
                    target_id=target.id,
                    reason="Blocked interaction with a graded submission control.",
                    message=(
                        "Academic integrity guardrail: I stopped before interacting "
                        "with a graded quiz/submission control."
                    ),
                    mode="refused",
                )

        if not request.native_actions and (
            decision.action in _NATIVE_ONLY_ACTIONS
            or (decision.action == "click" and target is not None and not target.href)
        ):
            return _native_action_handoff()

        if decision.action == "done":
            return BrowserStepResponse(
                action="done",
                value=decision.value,
                reason=decision.reason or "Goal completed.",
                message=decision.message or "Done!",
                mode="done",
            )
        if decision.action == "hand_off":
            return BrowserStepResponse(
                action="hand_off",
                value=decision.value,
                reason=decision.reason or "Handing off to you.",
                message=decision.message or "Your turn in the browser.",
                mode="handed_off",
            )

        next_snapshot: BrowserSnapshot | None = None
        clipped: SourceUploadView | None = None

        destination = None
        if decision.action == "navigate":
            destination = decision.value or request.snapshot.url
        elif decision.action == "click" and target is not None and target.href:
            destination = target.href

        if destination:
            url = normalize_browser_url(destination)
            cookie = (
                request.cookie
                if _origin(url) == _origin(request.snapshot.url)
                else None
            )
            next_snapshot = self.inspect(BrowserInspectRequest(url=url, cookie=cookie))
        elif decision.action == "clip_source":
            try:
                clipped = self.clip_to_sources(
                    course_id,
                    BrowserClipRequest(
                        url=request.snapshot.url,
                        cookie=request.cookie,
                        title=request.snapshot.title or None,
                        text=None if request.snapshot.is_pdf else request.snapshot.text,
                    ),
                )
            except sources_repo.DuplicateSourceError:
                return BrowserStepResponse(
                    action="done",
                    reason="Page content is already stored in course sources.",
                    message="This page is already saved in your course sources.",
                    mode="done",
                )

        return BrowserStepResponse(
            action=decision.action,
            target_id=target.id if target else decision.target_id,
            target_selector=target.selector if target else None,
            target_href=target.href if target else None,
            value=decision.value,
            reason=decision.reason or f"Performing {decision.action}.",
            message=decision.message or f"Running {decision.action}…",
            mode="done" if clipped is not None and decision.finish else "driving",
            snapshot=next_snapshot,
            clipped_source=clipped,
        )


def browser_service() -> BrowserService:
    return BrowserService()


__all__ = [
    "BrowserActionType",
    "BrowserAgentModelOutput",
    "BrowserClipRequest",
    "BrowserConnectWorkRequest",
    "BrowserElement",
    "BrowserFetchError",
    "BrowserHistoryEntry",
    "BrowserInspectRequest",
    "BrowserService",
    "BrowserSnapshot",
    "BrowserStepRequest",
    "BrowserStepResponse",
    "BrowserUrlError",
    "browser_service",
    "normalize_browser_url",
    "parse_browser_html",
]
