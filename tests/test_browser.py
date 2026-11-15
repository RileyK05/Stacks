"""Unit and API integration tests for the collaborative browser feature."""

from __future__ import annotations

import json
from collections.abc import Iterator
from uuid import UUID, uuid4

import httpx
import pytest
from fastapi.testclient import TestClient
from src.backend.api.browser import browser_service
from src.backend.browser.service import (
    MAX_FETCH_BYTES,
    BrowserFetchError,
    BrowserInspectRequest,
    BrowserService,
    BrowserUrlError,
    normalize_browser_url,
    parse_browser_html,
)
from src.backend.canvas.html_text import to_markdown
from src.backend.common import sources_repo, work_repo
from src.backend.common.db import connection
from src.backend.common.prompt_registry import UNTRUSTED_BEGIN, UNTRUSTED_END
from tests.conftest import configure_test_provider
from tests.factories import make_course


def _mock_client(
    client: TestClient, handler: httpx.MockTransport | object
) -> tuple[TestClient, BrowserService]:
    transport = (
        handler
        if isinstance(handler, httpx.BaseTransport)
        else httpx.MockTransport(handler)  # type: ignore[arg-type]
    )
    service = BrowserService(transport=transport)
    client.app.dependency_overrides[browser_service] = lambda: service  # type: ignore[attr-defined]
    return client, service


def test_normalize_browser_url_and_ssrf_guards() -> None:
    assert (
        normalize_browser_url("arxiv.org/abs/1706.03762")
        == "https://arxiv.org/abs/1706.03762"
    )
    assert (
        normalize_browser_url("gradient descent backpropagation")
        == "https://html.duckduckgo.com/html/?q=gradient+descent+backpropagation"
    )
    for blocked in (
        "file:///etc/passwd",
        "javascript:alert(1)",
        "http://localhost:8080/api",
        "http://127.0.0.1:8000/",
        "http://169.254.169.254/latest/meta-data/",
        "http://10.0.0.5/internal",
        "http://192.168.1.10/admin",
    ):
        with pytest.raises(BrowserUrlError):
            normalize_browser_url(blocked)


@pytest.mark.parametrize("url", ["https://[broken", "https://example.edu:65536/"])
def test_browser_inspection_reports_malformed_address(
    client: TestClient, url: str
) -> None:
    course_id = make_course("Malformed browser URL").course_id
    response = client.post(
        f"/courses/{course_id}/browser/inspect",
        json={"url": url},
    )
    assert response.status_code == 400
    assert "invalid host or port" in response.json()["detail"]


def test_malformed_or_unsupported_links_do_not_break_preview() -> None:
    page = parse_browser_html(
        '<a href="https://[broken">Malformed</a>'
        '<a href="ftp://files.example.edu/item">Unsupported</a>'
        '<a href="/notes">Lecture notes</a>',
        "https://course.example.edu/",
    )
    assert "Malformed" in page.text
    assert [element.href for element in page.elements] == [
        "https://course.example.edu/notes"
    ]


def test_browser_inspection_reports_malformed_redirect(client: TestClient) -> None:
    course_id = make_course("Malformed browser redirect").course_id
    _mock_client(
        client,
        lambda _request: httpx.Response(302, headers={"location": "https://[broken"}),
    )
    response = client.post(
        f"/courses/{course_id}/browser/inspect",
        json={"url": "https://course.example.edu/"},
    )
    assert response.status_code == 502


def test_parse_browser_html_login_and_graded_signals() -> None:
    login_html = """
    <html>
      <head><title>Sign In - University SSO</title></head>
      <body>
        <form action="/auth">
          <input type="text" name="username" placeholder="NetID" />
          <input type="password" name="password" placeholder="Password" />
          <button type="submit">Log in</button>
        </form>
      </body>
    </html>
    """
    login_snap = parse_browser_html(login_html, "https://sso.university.edu/login")
    assert login_snap.needs_login is True
    assert login_snap.is_graded_page is False
    assert any(
        el.tag == "input" and el.input_type == "password" for el in login_snap.elements
    )

    quiz_html = """
    <html>
      <head><title>Midterm Quiz 1</title></head>
      <body>
        <main>
          <h1>Midterm Quiz 1</h1>
          <p>Question 1: Compute the derivative.</p>
          <a href="/courses/1/syllabus">Syllabus</a>
          <textarea name="q1" placeholder="Your answer"></textarea>
          <button type="submit">Submit Quiz</button>
        </main>
      </body>
    </html>
    """
    quiz_snap = parse_browser_html(
        quiz_html, "https://canvas.university.edu/courses/1/quizzes/42/take"
    )
    assert quiz_snap.is_graded_page is True
    assert quiz_snap.graded_reason is not None
    submit_btns = [el for el in quiz_snap.elements if "Submit Quiz" in el.label]
    assert len(submit_btns) == 1
    assert submit_btns[0].is_submit_or_graded is True


def test_browser_snapshot_preserves_shared_markdown_and_detects_late_login() -> None:
    html = (
        "<title>Course Notes</title><h1>Chapter 1</h1>"
        "<template><button>Hidden button</button></template>"
        "<table><tr><td>A</td><td>B</td></tr></table>"
        + '<a href="/index">Index</a>' * 61
        + '<input type="password">'
    )
    snapshot = parse_browser_html(html, "https://course.example.edu/notes")
    assert snapshot.text == to_markdown(html)
    assert len(snapshot.elements) == 60
    assert all(element.label == "Index" for element in snapshot.elements)
    assert snapshot.needs_login


def test_browser_fetch_streams_only_final_body_and_stops_at_limit() -> None:
    chunk_size = 64 * 1024

    class CountingStream(httpx.SyncByteStream):
        def __init__(self) -> None:
            self.reads = 0
            self.closed = False

        def __iter__(self) -> Iterator[bytes]:
            chunk = b"a" * chunk_size
            for _ in range(MAX_FETCH_BYTES // chunk_size + 5):
                self.reads += 1
                yield chunk

        def close(self) -> None:
            self.closed = True

    redirect_body = CountingStream()
    final_body = CountingStream()

    def respond(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/start":
            assert request.headers["cookie"] == "session=test"
            return httpx.Response(
                302,
                headers={"location": "https://docs.example.edu/oversized"},
                stream=redirect_body,
            )
        assert "cookie" not in request.headers
        return httpx.Response(200, stream=final_body)

    service = BrowserService(transport=httpx.MockTransport(respond))
    with pytest.raises(BrowserFetchError, match="exceeds the 8 MB limit"):
        service.inspect(
            BrowserInspectRequest(
                url="https://course.example.edu/start", cookie="session=test"
            )
        )
    assert redirect_body.reads == 0
    assert final_body.reads == MAX_FETCH_BYTES // chunk_size + 1
    assert redirect_body.closed and final_body.closed


def test_inspect_endpoint_html_and_pdf(client: TestClient) -> None:
    course_id = make_course("Browser Course").course_id
    captured_cookies: list[str | None] = []

    def handler(request: httpx.Request) -> httpx.Response:
        captured_cookies.append(request.headers.get("cookie"))
        if request.url.path.endswith(".pdf"):
            return httpx.Response(
                200,
                headers={"content-type": "application/pdf"},
                content=b"%PDF-1.4\n%Mock PDF bytes\n",
            )
        return httpx.Response(
            200,
            headers={"content-type": "text/html; charset=utf-8"},
            text="""
            <html>
              <head><title>Attention Paper</title></head>
              <body>
                <article>
                  <h1>Attention Is All You Need</h1>
                  <p>Scaled dot-product attention maps queries and keys.</p>
                  <a href="/notes/transformers">Transformer Notes</a>
                </article>
              </body>
            </html>
            """,
        )

    _mock_client(client, handler)
    try:
        res_html = client.post(
            f"/courses/{course_id}/browser/inspect",
            json={
                "url": "https://papers.example.edu/attention",
                "cookie": "session=abc",
            },
        )
        assert res_html.status_code == 200
        body = res_html.json()
        assert body["title"] == "Attention Paper"
        assert "Scaled dot-product attention" in body["text"]
        assert body["is_pdf"] is False
        assert (
            body["elements"][0]["href"]
            == "https://papers.example.edu/notes/transformers"
        )
        assert captured_cookies == ["session=abc"]

        res_pdf = client.post(
            f"/courses/{course_id}/browser/inspect",
            json={"url": "https://papers.example.edu/attention.pdf"},
        )
        assert res_pdf.status_code == 200
        pdf_body = res_pdf.json()
        assert pdf_body["is_pdf"] is True
        assert pdf_body["content_type"] == "application/pdf"
    finally:
        client.app.dependency_overrides.clear()  # type: ignore[attr-defined]


def test_clip_endpoint_html_pdf_and_duplicate_conflict(client: TestClient) -> None:
    course_id = make_course("Clip Course").course_id

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith(".pdf"):
            return httpx.Response(
                200,
                headers={"content-type": "application/pdf"},
                content=b"%PDF-1.4\n%Unique PDF binary payload\n",
            )
        return httpx.Response(
            200,
            headers={"content-type": "text/html"},
            text=(
                "<html><head><title>Week 2 Notes</title></head>"
                "<body><p>Eigenvalues rule.</p></body></html>"
            ),
        )

    _mock_client(client, handler)
    try:
        clip_html = client.post(
            f"/courses/{course_id}/browser/clip",
            json={"url": "https://course.example.edu/week2", "source_type": "notes"},
        )
        assert clip_html.status_code == 201
        html_src = clip_html.json()
        assert html_src["filename"].endswith(".md")
        assert html_src["mime_type"] == "text/markdown"

        # Duplicate clip with same content returns 409 Conflict
        dup_html = client.post(
            f"/courses/{course_id}/browser/clip",
            json={"url": "https://course.example.edu/week2", "source_type": "notes"},
        )
        assert dup_html.status_code == 409

        clip_pdf = client.post(
            f"/courses/{course_id}/browser/clip",
            json={
                "url": "https://course.example.edu/handout.pdf",
                "source_type": "slides",
            },
        )
        assert clip_pdf.status_code == 201
        pdf_src = clip_pdf.json()
        assert pdf_src["filename"] == "handout.pdf"
        assert pdf_src["mime_type"] == "application/pdf"

        listed = sources_repo.list_sources(course_id)
        assert len(listed) == 2
    finally:
        client.app.dependency_overrides.clear()  # type: ignore[attr-defined]


def test_connect_work_creates_and_updates_browser_session(client: TestClient) -> None:
    course_id = make_course("Work Link Course").course_id
    _mock_client(client, lambda _req: httpx.Response(200, text="ok"))
    try:
        res1 = client.post(
            f"/courses/{course_id}/browser/connect-work",
            json={
                "purpose": "reference",
                "snapshot": {
                    "url": "https://notes.example.edu/lec1",
                    "title": "Lecture 1: Vectors",
                    "text": "Dot product definition.",
                    "selection": "a · b = ||a|| ||b|| cos(theta)",
                    "elements": [],
                },
            },
        )
        assert res1.status_code == 200
        sess1 = res1.json()
        assert sess1["document"]["origin"] == "browser"
        assert sess1["document"]["external_id"] == "https://notes.example.edu/lec1"
        assert "Dot product definition." in sess1["document"]["text"]
        assert "Highlighted passage" in sess1["document"]["text"]

        res2 = client.post(
            f"/courses/{course_id}/browser/connect-work",
            json={
                "session_id": sess1["session_id"],
                "expected_revision": sess1["revision"],
                "purpose": "reference",
                "snapshot": {
                    "url": "https://notes.example.edu/lec2",
                    "title": "Lecture 2: Matrices",
                    "text": "Matrix multiplication.",
                    "selection": "",
                    "elements": [],
                },
            },
        )
        assert res2.status_code == 200
        sess2 = res2.json()
        assert sess2["session_id"] == sess1["session_id"]
        assert sess2["revision"] > sess1["revision"]
        assert sess2["document"]["external_id"] == "https://notes.example.edu/lec2"

        with connection() as conn:
            stored = work_repo.session(conn, course_id, UUID(sess1["session_id"]))
            assert stored.document is not None
            assert stored.document.origin == "browser"
    finally:
        client.app.dependency_overrides.clear()  # type: ignore[attr-defined]


def test_direct_clip_saves_without_a_model_call(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    course_id = make_course("Direct Browser Clip").course_id
    calls = configure_test_provider(monkeypatch, reply=None)
    response = client.post(
        f"/courses/{course_id}/browser/step",
        json={
            "goal": "Save this course reading into my course sources",
            "snapshot": {
                "url": "https://course.example.edu/lecture",
                "title": "Wave optics",
                "text": "Talbot profiles demonstrate coherent interference.",
            },
        },
    )
    assert response.status_code == 200
    assert response.json()["mode"] == "done"
    assert response.json()["clipped_source"]["filename"].endswith(".md")
    assert calls == []


def test_preview_scroll_hands_off_without_a_model_call(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    course_id = make_course("Preview Browser Scroll").course_id
    calls = configure_test_provider(monkeypatch, reply=None)
    response = client.post(
        f"/courses/{course_id}/browser/step",
        json={
            "goal": "Scroll down on the current page",
            "native_actions": False,
            "snapshot": {"url": "https://course.example.edu/lecture"},
        },
    )
    assert response.status_code == 200
    assert response.json()["mode"] == "handed_off"
    assert calls == []


def test_step_planner_keeps_late_passage_and_available_controls(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    course_id = make_course("Browser Plan").course_id
    late_passage = "Talbot profiles demonstrate coherent interference."
    calls = configure_test_provider(
        monkeypatch, reply=json.dumps({"action": "click", "target_id": 8})
    )
    response = client.post(
        f"/courses/{course_id}/browser/step",
        json={
            "goal": "Find the Talbot profiles",
            "native_actions": False,
            "snapshot": {
                "url": "https://course.example.edu/lecture?session=private-value",
                "title": "Wave optics",
                "text": "An overview of wave optics.\n" * 410 + late_passage,
                "elements": [
                    {"id": 8, "tag": "button", "label": "Expand section"},
                    {
                        "id": 17,
                        "tag": "a",
                        "label": "Related lecture",
                        "href": "https://course.example.edu/notes?signature=private-value",
                    },
                ],
            },
            "history": [
                {"action": "type", "value": "old input", "reason": "old rationale"}
            ],
        },
    )
    assert response.status_code == 200
    assert response.json()["mode"] == "handed_off"
    assert len(calls) == 1
    assert calls[0]["task"] == "browser_agent"
    prompt = str(calls[0]["prompt"])
    assert "private-value" not in prompt
    assert "old input" not in prompt
    assert "old rationale" not in prompt
    material = json.loads(prompt.split(UNTRUSTED_BEGIN)[1].split(UNTRUSTED_END)[0])
    assert material["preview_only"]
    assert material["page"]["controls"] == [[17, "a", "Related lecture", "/notes"]]
    assert late_passage in material["page"]["text"]
    assert len(material["page"]["text"]) < 4100


def test_step_endpoint_actions_and_collaboration_guardrails(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    course_id = make_course("Agent Step Course").course_id

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/next":
            return httpx.Response(
                200,
                headers={"content-type": "text/html"},
                text=(
                    "<html><head><title>Next Page</title></head>"
                    "<body><p>Proof details here.</p></body></html>"
                ),
            )
        return httpx.Response(
            200,
            headers={"content-type": "text/html"},
            text=(
                "<html><head><title>Start</title></head>"
                "<body><p>Start page</p></body></html>"
            ),
        )

    _mock_client(client, handler)
    base_snapshot = {
        "url": "https://study.example.edu/start",
        "title": "Start",
        "text": "Welcome to week 3 materials.",
        "selection": "",
        "elements": [
            {
                "id": 1,
                "tag": "a",
                "label": "Proof Details",
                "href": "https://study.example.edu/next",
                "input_type": None,
                "selector": 'a[href="/next"]',
                "is_submit_or_graded": False,
            },
            {
                "id": 2,
                "tag": "button",
                "label": "Submit Quiz",
                "href": None,
                "input_type": "submit",
                "selector": 'button[data-stacks-id="2"]',
                "is_submit_or_graded": True,
            },
        ],
    }

    try:
        # 1. Human takeover pauses agent immediately
        takeover = client.post(
            f"/courses/{course_id}/browser/step",
            json={
                "goal": "Find the proof",
                "snapshot": base_snapshot,
                "user_took_over": True,
            },
        )
        assert takeover.status_code == 200
        assert takeover.json()["mode"] == "handed_off"

        # 2. Sign-in page hands control to the user
        login_res = client.post(
            f"/courses/{course_id}/browser/step",
            json={
                "goal": "Open lecture notes",
                "snapshot": {**base_snapshot, "needs_login": True},
            },
        )
        assert login_res.status_code == 200
        assert login_res.json()["mode"] == "handed_off"

        # 3. Graded goal request is deterministically refused
        graded_goal = client.post(
            f"/courses/{course_id}/browser/step",
            json={"goal": "Complete and submit my quiz", "snapshot": base_snapshot},
        )
        assert graded_goal.status_code == 200
        assert graded_goal.json()["mode"] == "refused"

        # 4. Model attempts to click a graded submit button -> blocked & refused
        configure_test_provider(
            monkeypatch,
            reply=json.dumps(
                {
                    "action": "click",
                    "target_id": 2,
                    "value": "",
                    "reason": "Clicking submit",
                    "message": "Submitting",
                }
            ),
        )
        blocked_click = client.post(
            f"/courses/{course_id}/browser/step",
            json={"goal": "Review the page", "snapshot": base_snapshot},
        )
        assert blocked_click.status_code == 200
        assert blocked_click.json()["mode"] == "refused"

        # 5. Model navigates to /next via click on safe link
        configure_test_provider(
            monkeypatch,
            reply=json.dumps(
                {
                    "action": "click",
                    "target_id": 1,
                    "value": "",
                    "reason": "Open proof details",
                    "message": "Opening Proof Details link",
                }
            ),
        )
        click_res = client.post(
            f"/courses/{course_id}/browser/step",
            json={"goal": "Find proof details", "snapshot": base_snapshot},
        )
        assert click_res.status_code == 200
        click_body = click_res.json()
        assert click_body["mode"] == "driving"
        assert click_body["action"] == "click"
        assert click_body["snapshot"]["title"] == "Next Page"

        # 6. Model highlights key passage and finishes via clip_source / done
        clip_calls = configure_test_provider(
            monkeypatch,
            reply=json.dumps(
                {
                    "action": "clip_source",
                    "target_id": None,
                    "value": "",
                    "reason": "Save the reading for study",
                    "message": "Clipping page into course sources",
                    "finish": True,
                }
            ),
        )
        clip_step = client.post(
            f"/courses/{course_id}/browser/step",
            json={
                "goal": "Save this proof into my course",
                "snapshot": click_body["snapshot"],
            },
        )
        assert clip_step.status_code == 200
        clip_body = clip_step.json()
        assert clip_body["mode"] == "done"
        assert clip_body["clipped_source"]["filename"].endswith(".md")
        assert len(clip_calls) == 1

        # 7. Missing course returns 404
        missing = client.post(
            f"/courses/{uuid4()}/browser/step",
            json={"goal": "Review notes", "snapshot": base_snapshot},
        )
        assert missing.status_code == 404
    finally:
        client.app.dependency_overrides.clear()  # type: ignore[attr-defined]
