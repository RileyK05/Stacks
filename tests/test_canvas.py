"""Canvas, read only: connect, link, sync files, pages, weeks and assignments.

Canvas is played by `FakeCanvas`, an `httpx.MockTransport` that answers the
REST endpoints a sync reads, with the shapes Canvas returns them in (Link
pagination, a 401 that carries WWW-Authenticate for a bad token and one
that does not for a hidden page, file downloads that redirect to a CDN).
Every request it sees must be a GET. The course and its people are
invented.
"""

from __future__ import annotations

import json
from collections.abc import Iterator
from datetime import UTC, date, datetime
from typing import Any
from uuid import UUID

import httpx
import pytest
from fastapi.testclient import TestClient
from src.backend.canvas import account, service
from src.backend.canvas.client import (
    CanvasAuthError,
    CanvasClient,
    CanvasForbiddenError,
    CanvasHostError,
    normalize_host,
)
from src.backend.canvas.html_text import to_markdown
from src.backend.canvas.sync import module_weeks, read_assignments
from src.backend.common import assessments, source_weeks, sources_repo
from src.backend.common.db import connection
from src.backend.common.schemas.assessments import AssessmentUpdate
from tests.factories import insert_chunk, insert_source

HOST = "https://canvas.example.edu"
CDN = "https://files.example-cdn.net"
TOKEN = "test-token-1234"
COURSE = 101


def _due(day: str) -> str:
    # Noon UTC is the same calendar day from UTC-11 to UTC+11.
    return f"{day}T12:00:00Z"


def _local(day: str) -> tuple[date, str]:
    moment = datetime.fromisoformat(_due(day).replace("Z", "+00:00")).astimezone()
    return moment.date(), moment.strftime("%H:%M")


class FakeCanvas:
    def __init__(self) -> None:
        self.requests: list[httpx.Request] = []
        self.session = "session-good"
        self.files_hidden = False
        self.downloads: list[int] = []
        self.files: dict[int, dict[str, Any]] = {
            11: self._file(
                11,
                "Week1_Overview.txt",
                "text/plain",
                b"Overview of the Atlantic world course.",
            ),
            12: self._file(
                12,
                "Ortega - Ports and Empire.txt",
                "text/plain",
                b"Ortega argues the ports made the empire.",
            ),
            13: self._file(13, "campus-map.png", "image/png", b"\x89PNG not really"),
        }
        self.announcements = [
            {
                "id": 9001,
                "title": "Exam scope update",
                "message": "<p>The midterm covers Week 2 only.</p>",
                "posted_at": "2026-09-20T12:00:00Z",
                "updated_at": "2026-09-20T12:00:00Z",
                "locked_for_user": False,
            }
        ]
        self.pages = {
            "week-2-guide": {
                "title": "Week 2 Guide",
                "updated_at": "2026-09-01T10:00:00Z",
                "body": "<h2>Before class</h2><ul><li>Read Ortega</li>"
                "<li>Bring one question</li></ul><script>track()</script>",
            }
        }
        self.modules: list[dict[str, Any]] = [
            {
                "id": 1,
                "name": "Week 1: Beginnings",
                "items": [{"type": "File", "content_id": 11, "title": "Overview"}],
            },
            {
                "id": 2,
                "name": "Week 2: Empires",
                "items": [
                    {"type": "File", "content_id": 12, "title": "Ortega"},
                    {"type": "Page", "page_url": "week-2-guide", "title": "Guide"},
                ],
            },
            {"id": 3, "name": "Course resources", "items": None},
        ]
        self.module_three_items = [{"type": "File", "content_id": 13, "title": "Map"}]
        self.course = {
            "id": COURSE,
            "name": "HIST 210: The Atlantic World",
            "course_code": "HIST 210",
            "apply_assignment_group_weights": True,
            "syllabus_body": "<h1>HIST 210</h1><p>Office hours Tuesdays.</p>"
            "<table><tr><td>Midterm Exam</td><td>30%</td></tr>"
            "<tr><td>Final Exam</td><td>30%</td></tr></table>",
            "term": {"name": "Fall 2026"},
        }
        self.groups: list[dict[str, Any]] = [
            {
                "id": 1,
                "name": "Exams",
                "group_weight": 60,
                "assignments": [
                    self._assignment(201, "Midterm Exam", 100, _due("2026-10-14")),
                    self._assignment(202, "Final Exam", 100, _due("2026-12-15")),
                ],
            },
            {
                "id": 2,
                "name": "Response Papers",
                "group_weight": 30,
                "assignments": [
                    self._assignment(
                        211,
                        "Response Paper 1",
                        10,
                        _due("2026-09-16"),
                        submission={
                            "score": 9,
                            "workflow_state": "graded",
                            "submitted_at": "2026-09-15T20:00:00Z",
                        },
                    ),
                    self._assignment(212, "Response Paper 2", 10, _due("2026-10-07")),
                ],
            },
            {
                "id": 3,
                "name": "Attendance",
                "group_weight": 10,
                "assignments": [
                    self._assignment(221, "Roll Call Attendance", 100, None),
                    self._assignment(
                        222, "Practice quiz", 0, None, types=["online_quiz"]
                    ),
                ],
            },
        ]

    @staticmethod
    def _file(file_id: int, name: str, mime: str, body: bytes) -> dict[str, Any]:
        return {
            "id": file_id,
            "display_name": name,
            "filename": name,
            "content-type": mime,
            "size": len(body),
            "url": f"{HOST}/files/{file_id}/download?verifier=v{file_id}",
            "updated_at": "2026-08-30T12:00:00Z",
            "body": body,
        }

    @staticmethod
    def _assignment(
        assignment_id: int,
        name: str,
        points: float,
        due: str | None,
        *,
        submission: dict[str, Any] | None = None,
        types: list[str] | None = None,
    ) -> dict[str, Any]:
        return {
            "id": assignment_id,
            "name": name,
            "points_possible": points,
            "due_at": due,
            "published": True,
            "submission_types": types or ["online_upload"],
            "submission": submission
            or {"score": None, "workflow_state": "unsubmitted", "submitted_at": None},
        }

    def transport(self) -> httpx.MockTransport:
        return httpx.MockTransport(self.handle)

    def handle(self, request: httpx.Request) -> httpx.Response:
        assert request.method == "GET", f"Canvas must only be read: {request.method}"
        self.requests.append(request)
        url = request.url
        if url.host == "files.example-cdn.net":
            assert "authorization" not in request.headers, "token sent off Canvas"
            assert "cookie" not in request.headers, "session sent off Canvas"
            file_id = int(url.path.rsplit("/", 1)[-1])
            self.downloads.append(file_id)
            return httpx.Response(200, content=self.files[file_id]["body"])
        cookie = request.headers.get("cookie")
        if cookie is not None:
            assert "authorization" not in request.headers
            if f"canvas_session={self.session}" not in cookie.split("; "):
                return httpx.Response(
                    401,
                    json={
                        "status": "unauthenticated",
                        "errors": [{"message": "user authorization required"}],
                    },
                )
            response = self._route(request)
            if response.headers.get("content-type", "").startswith("application/json"):
                # Canvas guards JSON it answers to a browser session.
                return httpx.Response(
                    response.status_code,
                    headers=response.headers,
                    content=b"while(1);" + response.content,
                )
            return response
        if request.headers.get("authorization") != f"Bearer {TOKEN}":
            return httpx.Response(
                401,
                headers={"WWW-Authenticate": 'Bearer realm="canvas-lms"'},
                json={"errors": [{"message": "Invalid access token."}]},
            )
        return self._route(request)

    def _route(self, request: httpx.Request) -> httpx.Response:
        url = request.url
        path = url.path
        if path.startswith("/files/") and path.endswith("/download"):
            file_id = int(path.split("/")[2])
            return httpx.Response(302, headers={"location": f"{CDN}/blob/{file_id}"})
        api = path.removeprefix("/api/v1/")
        if api == "users/self":
            return httpx.Response(
                200, json={"id": 7, "name": "Sam Rivera", "short_name": "Sam"}
            )
        if api == "courses":
            if url.params.get("page") == "2":
                return httpx.Response(
                    200,
                    json=[
                        {
                            "id": 102,
                            "name": "BIOL 101",
                            "course_code": "BIOL 101",
                            "term": {"name": "Fall 2026"},
                        },
                        {"id": 99, "access_restricted_by_date": True},
                    ],
                )
            return httpx.Response(
                200,
                json=[
                    {
                        key: self.course[key]
                        for key in ("id", "name", "course_code", "term")
                    }
                ],
                headers={
                    "link": f'<{HOST}/api/v1/courses?page=2&per_page=100>; rel="next"'
                },
            )
        if api == f"courses/{COURSE}":
            body = dict(self.course)
            if "syllabus_body" not in url.params.get_list("include[]"):
                body.pop("syllabus_body")
            return httpx.Response(200, json=body)
        if api == f"courses/{COURSE}/modules":
            return httpx.Response(200, json=self.modules)
        if api == f"courses/{COURSE}/modules/3/items":
            return httpx.Response(200, json=self.module_three_items)
        if api == f"courses/{COURSE}/files":
            if self.files_hidden:
                return httpx.Response(401, json={"status": "unauthorized"})
            return httpx.Response(
                200, json=[self._meta(f) for f in self.files.values()]
            )
        if api.startswith(f"courses/{COURSE}/files/"):
            file_id = int(api.rsplit("/", 1)[-1])
            return httpx.Response(200, json=self._meta(self.files[file_id]))
        if api == f"courses/{COURSE}/discussion_topics":
            assert url.params.get("only_announcements") == "true"
            return httpx.Response(200, json=self.announcements)
        if api.startswith(f"courses/{COURSE}/pages/"):
            slug = api.rsplit("/", 1)[-1]
            return httpx.Response(200, json=self.pages[slug])
        if api == f"courses/{COURSE}/assignment_groups":
            assert set(url.params.get_list("include[]")) == {
                "assignments",
                "submission",
            }
            return httpx.Response(200, json=self.groups)
        return httpx.Response(404, json={"errors": [{"message": "not found"}]})

    @staticmethod
    def _meta(entry: dict[str, Any]) -> dict[str, Any]:
        return {key: value for key, value in entry.items() if key != "body"}


@pytest.fixture
def canvas(monkeypatch: pytest.MonkeyPatch) -> Iterator[FakeCanvas]:
    fake = FakeCanvas()
    monkeypatch.setattr(account, "transport_factory", fake.transport)
    yield fake
    service.wait()
    service._jobs.clear()
    service._threads.clear()


def _connect(client: TestClient) -> None:
    response = client.put(
        "/canvas/connection", json={"host": "canvas.example.edu", "token": TOKEN}
    )
    assert response.status_code == 200, response.text


def _linked_id() -> UUID:
    (link,) = service.links()
    return link.course_id


def _sources(course_id: UUID) -> dict[str, Any]:
    return {source.filename: source for source in sources_repo.list_sources(course_id)}


def _rows(course_id: UUID) -> dict[str, assessments.Assessment]:
    with connection() as conn:
        return {a.title: a for a in assessments.list_assessments(conn, course_id)}


def _sync(client: TestClient, course_id: UUID) -> dict[str, Any]:
    response = client.post(f"/courses/{course_id}/canvas/sync")
    assert response.status_code == 202, response.text
    service.wait()
    state = client.get(f"/courses/{course_id}/canvas").json()
    assert state["job"]["state"] == "done", state
    return state["last_result"]


# --- the client ---------------------------------------------------------------


def test_a_pasted_address_becomes_the_sites_https_origin() -> None:
    assert normalize_host("canvas.example.edu") == HOST
    assert normalize_host(" https://Canvas.Example.edu/courses/101/modules ") == HOST
    assert normalize_host("http://localhost:3000") == "http://localhost:3000"
    for bad in ("", "not a host", "http://canvas.example.edu", "ftp://x.edu"):
        with pytest.raises(CanvasHostError):
            normalize_host(bad)


def test_the_client_only_reads_and_keeps_the_token_on_canvas(
    canvas: FakeCanvas,
) -> None:
    with CanvasClient(HOST, TOKEN, transport=canvas.transport()) as client:
        assert not any(
            hasattr(client, verb) for verb in ("post", "put", "patch", "delete")
        )
        courses = list(client.paginate("courses"))
        handle = client.download(
            f"{HOST}/files/11/download?verifier=v11", max_bytes=1000
        )
        assert handle.read() == canvas.files[11]["body"]
    assert [c.get("id") for c in courses] == [COURSE, 102, 99]
    # The CDN request carried no token (FakeCanvas asserts it); Canvas did.
    assert canvas.downloads == [11]
    assert all(
        r.headers["authorization"] == f"Bearer {TOKEN}"
        for r in canvas.requests
        if r.url.host == "canvas.example.edu"
    )


def test_a_next_link_off_canvas_is_not_followed() -> None:
    seen: list[str] = []

    def handle(request: httpx.Request) -> httpx.Response:
        seen.append(str(request.url.host))
        return httpx.Response(
            200,
            json=[{"id": 1}],
            headers={"link": '<https://evil.example.com/x>; rel="next"'},
        )

    with CanvasClient(HOST, TOKEN, transport=httpx.MockTransport(handle)) as client:
        assert list(client.paginate("courses")) == [{"id": 1}]
    assert seen == ["canvas.example.edu"]


def test_a_bad_token_and_a_hidden_page_are_told_apart(canvas: FakeCanvas) -> None:
    with (
        CanvasClient(HOST, "wrong", transport=canvas.transport()) as client,
        pytest.raises(CanvasAuthError),
    ):
        client.get("users/self")
    canvas.files_hidden = True
    with (
        CanvasClient(HOST, TOKEN, transport=canvas.transport()) as client,
        pytest.raises(CanvasForbiddenError),
    ):
        client.get(f"courses/{COURSE}/files")


def test_pages_become_markdown_without_scripts() -> None:
    text = to_markdown(
        "<h2>Before class</h2><p>Read&nbsp;this.</p><ul><li>One</li><li>Two</li></ul>"
        "<table><tr><th>Exam</th><td>30%</td></tr></table><style>x{}</style>",
        title="Guide",
    )
    assert (
        text
        == "# Guide\n\n## Before class\n\nRead this.\n\n- One\n- Two\n\nExam | 30%\n"
    )
    assert to_markdown("<p> </p><script>x()</script>") == ""


# --- what a sync reads ----------------------------------------------------------


def test_assignment_weights_follow_the_gradebook(canvas: FakeCanvas) -> None:
    found = {
        a.title: a
        for a in read_assignments(canvas.groups, group_weighted=True, zone=UTC)
    }
    assert {title: a.weight for title, a in found.items()} == {
        "Midterm Exam": 30.0,
        "Final Exam": 30.0,
        "Response Paper 1": 15.0,
        "Response Paper 2": 15.0,
        "Roll Call Attendance": 10.0,
        "Practice quiz": None,
    }
    paper = found["Response Paper 1"]
    assert (paper.grade, paper.done, paper.kind, paper.group) == (
        90.0,
        True,
        "paper",
        "Response Papers",
    )
    assert found["Practice quiz"].kind == "quiz"
    assert found["Roll Call Attendance"].kind == "participation"
    assert (found["Midterm Exam"].due_date, found["Midterm Exam"].due_time) == (
        date(2026, 10, 14),
        "12:00",
    )
    by_points = {
        a.title: a.weight
        for a in read_assignments(canvas.groups, group_weighted=False, zone=UTC)
    }
    assert by_points["Midterm Exam"] == round(100 * 100 / 320, 2)


def test_only_modules_that_name_a_week_place_material() -> None:
    weeks = module_weeks(
        [
            {"name": "Week 3: Parties", "items": [{"type": "File", "content_id": 5}]},
            {"name": "Module 4", "items": [{"type": "File", "content_id": 6}]},
            {
                "name": "Wk 4 - Reform",
                "items": [
                    {"type": "Page", "page_url": "p"},
                    {"type": "File", "content_id": 5},
                ],
            },
        ]
    )
    assert weeks == {("file", "5"): {3, 4}, ("page", "p"): {4}}


# --- connect, link, sync --------------------------------------------------------


def test_connecting_keeps_the_token_in_the_credential_store_only(
    client: TestClient, canvas: FakeCanvas, _memory_keyring: dict[str, str]
) -> None:
    bad = client.put(
        "/canvas/connection", json={"host": "canvas.example.edu", "token": "nope"}
    )
    assert bad.status_code == 401
    assert client.get("/canvas/connection").json() == {
        "connected": False,
        "host": None,
        "user_name": None,
        "method": None,
    }
    _connect(client)
    assert client.get("/canvas/connection").json() == {
        "connected": True,
        "host": HOST,
        "user_name": "Sam",
        "method": "token",
    }
    assert _memory_keyring == {account.SECRET_NAME: TOKEN}
    with connection() as conn:
        dump = "\n".join(conn.iterdump())
    assert TOKEN not in dump
    assert client.delete("/canvas/connection").status_code == 204
    assert _memory_keyring == {}
    assert client.get("/canvas/courses").status_code == 409


SESSION_COOKIE = "log_session_id=abc; canvas_session=session-good; _csrf_token=xyz"


def _sign_in(client: TestClient, cookie: str = SESSION_COOKIE) -> Any:
    return client.put(
        "/canvas/session", json={"host": "canvas.example.edu", "cookie": cookie}
    )


def test_a_sign_in_session_connects_where_tokens_are_off(
    client: TestClient, canvas: FakeCanvas, _memory_keyring: dict[str, str]
) -> None:
    # The window was opened but the student has not finished signing in.
    early = _sign_in(client, "log_session_id=abc")
    assert early.status_code == 401
    assert "sign-in has ended" in early.json()["detail"]
    assert client.get("/canvas/connection").json()["connected"] is False

    signed_in = _sign_in(client)
    assert signed_in.status_code == 200, signed_in.text
    assert signed_in.json() == {
        "connected": True,
        "host": HOST,
        "user_name": "Sam",
        "method": "session",
    }
    assert _memory_keyring == {account.SESSION_SECRET_NAME: SESSION_COOKIE}
    with connection() as conn:
        assert "session-good" not in "\n".join(conn.iterdump())

    # The whole sync runs on the session: the course list, files through
    # the CDN redirect (no cookie off Canvas), assignments.
    listed = client.get("/canvas/courses").json()
    assert [c["canvas_course_id"] for c in listed] == [COURSE, 102]
    client.post(f"/canvas/courses/{COURSE}/link", json={})
    service.wait()
    course_id = _linked_id()
    result = client.get(f"/courses/{course_id}/canvas").json()["last_result"]
    assert (result["added"], result["assignments"], result["announcements"]) == (
        5,
        6,
        1,
    )
    on_canvas = [r for r in canvas.requests if r.url.host == "canvas.example.edu"]
    assert on_canvas and all("cookie" in r.headers for r in on_canvas[1:])
    assert not any("x-csrf-token" in r.headers for r in canvas.requests)


def test_an_ended_session_asks_to_sign_in_again(
    client: TestClient, canvas: FakeCanvas, _memory_keyring: dict[str, str]
) -> None:
    assert _sign_in(client).status_code == 200
    client.post(f"/canvas/courses/{COURSE}/link", json={})
    service.wait()
    course_id = _linked_id()
    canvas.session = "session-renewed"
    client.post(f"/courses/{course_id}/canvas/sync")
    service.wait()
    state = client.get(f"/courses/{course_id}/canvas").json()
    assert state["job"]["state"] == "failed"
    assert "Sign in to Canvas again" in state["last_result"]["error"]
    # Signing in again replaces the session, and a token connect would
    # replace it in turn: one way in at a time.
    assert _sign_in(client, "canvas_session=session-renewed").status_code == 200
    _connect(client)
    assert _memory_keyring == {account.SECRET_NAME: TOKEN}


def test_the_client_needs_exactly_one_credential() -> None:
    with pytest.raises(ValueError):
        CanvasClient(HOST)
    with pytest.raises(ValueError):
        CanvasClient(HOST, TOKEN, cookie="canvas_session=x")


def test_canvas_courses_list_what_the_student_can_open(
    client: TestClient, canvas: FakeCanvas
) -> None:
    _connect(client)
    listed = client.get("/canvas/courses").json()
    assert [(c["canvas_course_id"], c["term"], c["course_id"]) for c in listed] == [
        (COURSE, "Fall 2026", None),
        (102, "Fall 2026", None),
    ]


def test_linking_creates_the_course_and_syncs_it(
    client: TestClient, canvas: FakeCanvas
) -> None:
    _connect(client)
    response = client.post(f"/canvas/courses/{COURSE}/link", json={})
    assert response.status_code == 201, response.text
    service.wait()
    course_id = _linked_id()
    assert (
        client.get(f"/courses/{course_id}").json()["name"]
        == "HIST 210: The Atlantic World"
    )
    state = client.get(f"/courses/{course_id}/canvas").json()
    assert state["linked"] and state["job"]["state"] == "done"
    result = state["last_result"]
    assert (result["added"], result["assignments"], result["weeks"]) == (5, 6, 3)
    assert result["announcements"] == 1
    assert result["skipped"] == [
        {"name": "campus-map.png", "reason": "not a file type Stacks reads"}
    ]

    found = _sources(course_id)
    assert set(found) == {
        "Week1_Overview.txt",
        "Ortega - Ports and Empire.txt",
        "Week 2 Guide.md",
        "Announcement - Exam scope update.md",
        "HIST 210 syllabus (Canvas).md",
    }
    assert found["HIST 210 syllabus (Canvas).md"].source_type == "syllabus"
    assert found["Announcement - Exam scope update.md"].source_type == "notes"
    assert all(source.status == "uploaded" for source in found.values())
    with connection() as conn:
        weeks = source_weeks.course_weeks(conn, course_id)
    assert weeks[
        found["Ortega - Ports and Empire.txt"].source_id
    ] == source_weeks.SourceWeeks((2,), "canvas")
    assert weeks[found["Week 2 Guide.md"].source_id].weeks == (2,)

    rows = _rows(course_id)
    midterm = rows["Midterm Exam"]
    assert (midterm.origin, midterm.weight, midterm.kind, midterm.canvas_group) == (
        "canvas",
        30.0,
        "exam",
        "Exams",
    )
    assert (midterm.due_date, midterm.due_time) == _local("2026-10-14")
    assert (rows["Response Paper 1"].grade, rows["Response Paper 1"].status) == (
        90.0,
        "done",
    )
    assert rows["Response Paper 1"].grade_from_canvas
    standing = client.get(f"/courses/{course_id}/assessments").json()["standing"]
    assert standing["total_weight"] == 100.0 and standing["current_percent"] == 90.0

    again = client.post(f"/canvas/courses/{COURSE}/link", json={})
    assert again.status_code == 409


def test_a_second_sync_downloads_only_what_changed(
    client: TestClient, canvas: FakeCanvas
) -> None:
    _connect(client)
    client.post(f"/canvas/courses/{COURSE}/link", json={})
    service.wait()
    course_id = _linked_id()
    first = canvas.downloads[:]
    second = _sync(client, course_id)
    assert canvas.downloads == first
    assert (second["added"], second["updated"], second["unchanged"]) == (0, 0, 6)

    # The instructor fixes a typo; the student had set its week by hand.
    old = _sources(course_id)["Ortega - Ports and Empire.txt"]
    sources_repo.set_source_weeks(course_id, old.source_id, [5])
    canvas.files[12]["body"] = b"Ortega argues the ports built the empire."
    canvas.files[12]["updated_at"] = "2026-09-10T09:00:00Z"
    third = _sync(client, course_id)
    assert (third["added"], third["updated"]) == (0, 1)
    new = _sources(course_id)["Ortega - Ports and Empire.txt"]
    assert new.source_id != old.source_id
    assert sources_repo.get_source(course_id, old.source_id) is None
    assert (new.weeks, new.week_origin) == ([5], "user")


def test_a_source_the_student_deleted_is_not_brought_back(
    client: TestClient, canvas: FakeCanvas
) -> None:
    _connect(client)
    client.post(f"/canvas/courses/{COURSE}/link", json={})
    service.wait()
    course_id = _linked_id()
    overview = _sources(course_id)["Week1_Overview.txt"]
    assert sources_repo.delete_source(course_id, overview.source_id)
    canvas.files[11]["updated_at"] = "2026-09-20T09:00:00Z"
    _sync(client, course_id)
    assert "Week1_Overview.txt" not in _sources(course_id)


def test_a_hidden_files_page_falls_back_to_module_files(
    client: TestClient, canvas: FakeCanvas
) -> None:
    canvas.files_hidden = True
    _connect(client)
    client.post(f"/canvas/courses/{COURSE}/link", json={})
    service.wait()
    course_id = _linked_id()
    result = client.get(f"/courses/{course_id}/canvas").json()["last_result"]
    assert "Files page is hidden" in result["notes"][0]
    assert {"Week1_Overview.txt", "Ortega - Ports and Empire.txt"} <= set(
        _sources(course_id)
    )


def test_a_file_already_picked_by_hand_is_adopted_not_duplicated(
    client: TestClient, canvas: FakeCanvas
) -> None:
    _connect(client)
    course = client.post("/courses", json={"name": "Atlantic World"}).json()
    course_id = UUID(course["course_id"])
    upload = client.post(
        f"/courses/{course_id}/sources",
        files={"file": ("my-overview.txt", canvas.files[11]["body"], "text/plain")},
    )
    assert upload.status_code == 201
    linked = client.post(
        f"/canvas/courses/{COURSE}/link", json={"course_id": str(course_id)}
    )
    assert linked.status_code == 201
    service.wait()
    names = set(_sources(course_id))
    assert "my-overview.txt" in names and "Week1_Overview.txt" not in names


def test_a_failed_sync_is_reported_and_keeps_what_was_there(
    client: TestClient, canvas: FakeCanvas
) -> None:
    _connect(client)
    client.post(f"/canvas/courses/{COURSE}/link", json={})
    service.wait()
    course_id = _linked_id()
    before = set(_sources(course_id))
    canvas.groups = []
    original = canvas.handle

    def broken(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/modules"):
            return httpx.Response(500)
        return original(request)

    canvas.handle = broken  # type: ignore[method-assign]
    client.post(f"/courses/{course_id}/canvas/sync")
    service.wait()
    state = client.get(f"/courses/{course_id}/canvas").json()
    assert state["job"]["state"] == "failed"
    assert "500" in state["last_result"]["error"]
    assert state["last_synced_at"] is not None
    assert set(_sources(course_id)) == before
    assert len(_rows(course_id)) == 6


# --- assessments: Canvas with the syllabus and the student ---------------------

SYLLABUS = """\
Fall 2026 Grading
Midterm Exam 30% (Oct 14)
Final Exam 30%
Response Papers 30%
Class Attendance 10%
"""


def _with_pdf_syllabus(client: TestClient) -> tuple[UUID, UUID]:
    course = client.post("/courses", json={"name": "Atlantic World"}).json()
    course_id = UUID(course["course_id"])
    syllabus = insert_source(course_id, filename="HIST210_Syllabus_F26.pdf")
    with connection() as conn:
        conn.execute(
            "UPDATE sources SET source_type = 'syllabus' WHERE source_id = ?",
            (syllabus,),
        )
        conn.commit()
    insert_chunk(syllabus, SYLLABUS, label="page 1")
    with connection() as conn:
        assessments.refresh_syllabus_assessments(conn, course_id)
        conn.commit()
    return course_id, syllabus


def test_canvas_takes_over_the_syllabus_rows_it_names(
    client: TestClient, canvas: FakeCanvas
) -> None:
    course_id, _ = _with_pdf_syllabus(client)
    before = _rows(course_id)
    assert set(before) == {
        "Midterm Exam",
        "Final Exam",
        "Response Papers",
        "Class Attendance",
    }
    client.patch(
        f"/courses/{course_id}/assessments/{before['Midterm Exam'].assessment_id}",
        json={"status": "done"},
    )
    _connect(client)
    client.post(f"/canvas/courses/{COURSE}/link", json={"course_id": str(course_id)})
    service.wait()
    rows = _rows(course_id)
    # The midterm row is the same row, now Canvas's, keeping its progress
    # and the syllabus line it was first read from.
    midterm = rows["Midterm Exam"]
    assert midterm.assessment_id == before["Midterm Exam"].assessment_id
    assert (
        midterm.origin,
        midterm.from_syllabus,
        midterm.from_canvas,
        midterm.status,
    ) == ("canvas", True, True, "done")
    assert midterm.evidence and midterm.evidence[0].label == "page 1"
    # "Response Papers" and "Class Attendance" are Canvas's to report now:
    # by its assignments and by its "Attendance" group.
    assert "Response Papers" not in rows and "Class Attendance" not in rows
    assert sum(row.weight or 0 for row in rows.values()) == 100.0


def test_canvas_grades_follow_the_gradebook_but_never_overwrite_a_typed_one(
    client: TestClient, canvas: FakeCanvas
) -> None:
    _connect(client)
    client.post(f"/canvas/courses/{COURSE}/link", json={})
    service.wait()
    course_id = _linked_id()
    rows = _rows(course_id)
    second = rows["Response Paper 2"]
    client.patch(
        f"/courses/{course_id}/assessments/{second.assessment_id}", json={"grade": 70}
    )
    # A regrade of paper 1 and a grade for paper 2 arrive.
    papers = canvas.groups[1]["assignments"]
    papers[0]["submission"]["score"] = 10
    papers[1]["submission"] = {
        "score": 8,
        "workflow_state": "graded",
        "submitted_at": None,
    }
    _sync(client, course_id)
    rows = _rows(course_id)
    assert (
        rows["Response Paper 1"].grade,
        rows["Response Paper 1"].grade_from_canvas,
    ) == (100.0, True)
    assert (
        rows["Response Paper 2"].grade,
        rows["Response Paper 2"].grade_from_canvas,
    ) == (70.0, False)
    assert rows["Response Paper 2"].status == "done"


def test_edits_dismissals_and_removed_assignments(
    client: TestClient, canvas: FakeCanvas
) -> None:
    _connect(client)
    client.post(f"/canvas/courses/{COURSE}/link", json={})
    service.wait()
    course_id = _linked_id()
    rows = _rows(course_id)
    final = rows["Final Exam"]
    edited = client.patch(
        f"/courses/{course_id}/assessments/{final.assessment_id}",
        json={"due_time": "09:00"},
    )
    assert edited.json()["origin"] == "user"
    quiz = rows["Practice quiz"]
    assert (
        client.delete(
            f"/courses/{course_id}/assessments/{quiz.assessment_id}"
        ).status_code
        == 204
    )
    canvas.groups[0]["assignments"][1]["due_at"] = _due("2026-12-16")
    # The instructor deletes Response Paper 2 and paper 1 (graded) alike.
    canvas.groups[1]["assignments"] = []
    _sync(client, course_id)
    rows = _rows(course_id)
    assert (rows["Final Exam"].due_date, rows["Final Exam"].due_time) == (
        date(2026, 12, 15),
        "09:00",
    )
    assert rows["Practice quiz"].status == "dismissed"
    assert "Response Paper 2" not in rows
    kept = rows["Response Paper 1"]
    assert (kept.origin, kept.from_canvas, kept.grade) == ("user", False, 90.0)

    restored = client.post(
        f"/courses/{course_id}/assessments/{final.assessment_id}/use-canvas"
    )
    assert restored.status_code == 200
    assert (restored.json()["origin"], restored.json()["due_date"]) == (
        "canvas",
        _local("2026-12-16")[0].isoformat(),
    )
    assert (
        client.post(
            f"/courses/{course_id}/assessments/{kept.assessment_id}/use-canvas"
        ).status_code
        == 409
    )
    assert (
        client.post(
            f"/courses/{course_id}/assessments/{quiz.assessment_id}/use-canvas"
        ).json()["status"]
        == "open"
    )


def test_unlinking_keeps_what_was_synced(
    client: TestClient, canvas: FakeCanvas
) -> None:
    _connect(client)
    client.post(f"/canvas/courses/{COURSE}/link", json={})
    service.wait()
    course_id = _linked_id()
    assert client.delete(f"/courses/{course_id}/canvas").status_code == 204
    assert client.get(f"/courses/{course_id}/canvas").json()["linked"] is False
    assert len(_sources(course_id)) == 5 and len(_rows(course_id)) == 6
    assert client.post(f"/courses/{course_id}/canvas/sync").status_code == 404


def test_canvas_rows_travel_in_an_export_as_the_students(
    client: TestClient, canvas: FakeCanvas
) -> None:
    _connect(client)
    client.post(f"/canvas/courses/{COURSE}/link", json={})
    service.wait()
    course_id = _linked_id()
    with connection() as conn:
        exported = assessments.export_assessments(conn, course_id)
    assert {item.origin for item in exported} == {"user"}
    assert {item.title for item in exported} >= {"Midterm Exam", "Response Paper 1"}
    assert json.loads(exported[0].model_dump_json())["origin"] == "user"


def test_a_typed_grade_on_a_canvas_row_is_kept_through_update(
    client: TestClient, canvas: FakeCanvas
) -> None:
    _connect(client)
    client.post(f"/canvas/courses/{COURSE}/link", json={})
    service.wait()
    course_id = _linked_id()
    paper = _rows(course_id)["Response Paper 1"]
    with connection() as conn:
        # Marking it open again does not take the grade from Canvas.
        updated = assessments.update_assessment(
            conn, course_id, paper.assessment_id, AssessmentUpdate(status="open")
        )
        conn.commit()
    assert (
        updated is not None and updated.grade_from_canvas and updated.status == "open"
    )
