"""Tenant isolation, route by route (security rules 5 and 6).

Two owners share one database. Owner A creates a course with a source and
passage, an assessment, a chat, an artifact, an assistant thread and a note.
Owner B then calls **every route the API mounts**, with A's ids wherever a
path names one, and with bodies built from each route's own schema. The route
list comes from the app's OpenAPI schema, so a route added later is covered
without touching this file.

For every one of B's calls:
- nothing crashes (no 5xx);
- none of A's secret markers appears in the response;
- a route whose path names one of A's ids answers 404 (another owner's
  resource is simply not found), or 422 when B's generated body is rejected
  before the handler runs.
Afterwards, every row A owns, in every owner-scoped table, is unchanged.

Skipped: device-level routes that hold no owner data and act on the machine
itself (the bundled runtime, the Office add-in, OS dialogs, screenshots,
device settings, the Canvas connection). They aren't mounted on web.
"""

from __future__ import annotations

import json
import re
from collections.abc import Iterator
from dataclasses import replace
from typing import Any
from uuid import UUID, uuid4

import pytest
from fastapi.testclient import TestClient
from src.backend import ports
from src.backend.common.db import connection
from src.backend.ports.actor import Actor, bind

# Runs on both dialects; on Postgres row-level security is the second layer.
pytestmark = pytest.mark.usefixtures("dialect")

SKIPPED_PREFIXES = (
    "/runtime",
    "/office",
    "/settings/",  # device configuration; /settings/usage is checked below
    "/canvas/",
    "/companion/live-policy",
    "/companion/windows",
    "/companion/capture",
    "/assistant/capabilities",
    "/assistant/permissions",
    "/health",
)
CHECKED_DESPITE_PREFIX = ("/settings/usage",)

MARKERS = (
    "A-secret-course-name",
    "A-secret-passage",
    "A-secret-assessment",
    "A-secret-note",
    "A-secret-artifact",
    "A-secret-chat",
    "A-secret-thread",
)


def _actor(owner: UUID) -> Actor:
    return Actor(owner_id=owner, edition="desktop", authenticated_by="app_token")


@pytest.fixture
def two_owners() -> Iterator[dict[str, Any]]:
    owners = {"A": uuid4(), "B": uuid4()}
    acting = {"as": owners["A"]}
    # Keep the dialect's database (SQLite or Postgres); swap only who acts.
    ports.use_edition(
        replace(ports.active(), current_actor=lambda request: _actor(acting["as"]))
    )
    try:
        yield {"owners": owners, "acting": acting}
    finally:
        ports.use_edition(None)


def _seed_owner_a(client: TestClient, owners: dict[str, UUID]) -> dict[str, UUID]:
    from src.backend.common import artifacts_repo, conversations_repo
    from tests.factories import add_chunk, make_course

    with bind(_actor(owners["A"])):
        course = make_course("A-secret-course-name")
        chunk = add_chunk(course.course_id, "A-secret-passage about eigenvalues.")
        with connection() as conn:
            source_id = conn.execute(
                "SELECT source_id FROM chunks WHERE chunk_id = ?", (chunk,)
            ).fetchone()["source_id"]
        conversation = conversations_repo.create(course.course_id, "A-secret-chat")
        artifact = artifacts_repo.create(
            course.course_id,
            kind="doc",
            title="A-secret-artifact",
            content={"markdown": "A-secret-artifact body"},
        )
    assessment = client.post(
        f"/courses/{course.course_id}/assessments",
        json={"title": "A-secret-assessment", "kind": "exam"},
    )
    assert assessment.status_code == 201, assessment.text
    thread = client.post("/assistant/threads", json={"title": "A-secret-thread"})
    assert thread.status_code in (200, 201), thread.text
    note = client.post(
        "/assistant/notes",
        json={"text": "A-secret-note", "course_id": str(course.course_id)},
    )
    assert note.status_code in (200, 201), note.text
    return {
        "course_id": course.course_id,
        "source_id": source_id,
        "chunk_id": chunk,
        "conversation_id": conversation.conversation_id,
        "artifact_id": artifact.artifact_id,
        "assessment_id": UUID(assessment.json()["assessment_id"]),
        "thread_id": UUID(thread.json()["thread_id"]),
        "note_id": UUID(note.json()["note_id"]),
    }


def _owned_tables() -> list[str]:
    with connection() as conn:
        if ports.database().dialect == "postgres":
            rows = conn.execute(
                "SELECT table_name AS name FROM information_schema.columns"
                " WHERE table_schema = 'public' AND column_name = 'owner_id'"
            ).fetchall()
        else:
            rows = conn.execute(
                "SELECT m.name FROM sqlite_master AS m WHERE m.type = 'table'"
                " AND EXISTS (SELECT 1 FROM pragma_table_info(m.name) AS c"
                "             WHERE c.name = 'owner_id')"
            ).fetchall()
    return sorted(row["name"] for row in rows)


def _owned_snapshot(owner: UUID) -> dict[str, str]:
    """Every row `owner` has, table by table, read as that owner (on
    Postgres, row-level security shows nothing else)."""
    snapshot = {}
    with bind(_actor(owner)), connection() as conn:
        for table in _owned_tables():
            rows = conn.execute(
                f"SELECT * FROM {table} WHERE owner_id = ?", (str(owner),)
            ).fetchall()
            snapshot[table] = json.dumps(
                sorted(
                    json.dumps(dict(row), default=str, sort_keys=True) for row in rows
                )
            )
    return snapshot


def _resolve(spec: dict[str, Any], schema: dict[str, Any]) -> dict[str, Any]:
    while "$ref" in schema:
        schema = spec["components"]["schemas"][schema["$ref"].rsplit("/", 1)[1]]
    return schema


def _example(
    spec: dict[str, Any], schema: dict[str, Any], ids: dict[str, UUID], name: str = ""
) -> Any:
    schema = _resolve(spec, schema)
    for key in ("anyOf", "oneOf"):
        if key in schema:
            options = [s for s in schema[key] if s.get("type") != "null"]
            return _example(spec, options[0], ids, name) if options else None
    if "allOf" in schema:
        return _example(spec, schema["allOf"][0], ids, name)
    if "const" in schema:
        return schema["const"]
    if "enum" in schema:
        return schema["enum"][0]
    if "default" in schema and schema["default"] is not None:
        return schema["default"]
    kind = schema.get("type")
    if kind == "object" or "properties" in schema:
        properties = schema.get("properties", {})
        return {
            prop: _example(spec, properties[prop], ids, prop)
            for prop in schema.get("required", [])
            if prop in properties
        }
    if kind == "array":
        count = max(schema.get("minItems", 0), 0)
        return [
            _example(spec, schema.get("items", {}), ids, name) for _ in range(count)
        ]
    if kind == "integer":
        return max(schema.get("minimum", 0), 0) or 1
    if kind == "number":
        return 1
    if kind == "boolean":
        return False
    if kind == "string":
        if schema.get("format") == "uuid":
            return str(ids.get(name, uuid4()))
        if schema.get("format") == "date":
            return "2030-01-15"
        if schema.get("format") == "date-time":
            return "2030-01-15T10:00:00Z"
        return "x" * max(schema.get("minLength", 1), 1)
    return None


def _path_value(param: str, ids: dict[str, UUID]) -> str:
    if param in ids:
        return str(ids[param])
    if param in ("number", "page_number"):
        return "1"
    if param == "index":
        return "0"
    return str(uuid4())


def _routes(spec: dict[str, Any]) -> Iterator[tuple[str, str, dict[str, Any]]]:
    for path, operations in spec["paths"].items():
        if path.startswith(SKIPPED_PREFIXES) and not path.startswith(
            CHECKED_DESPITE_PREFIX
        ):
            continue
        for method, operation in operations.items():
            yield path, method.upper(), operation


def test_another_owner_reaches_none_of_owner_as_data(
    client: TestClient, two_owners: dict[str, Any]
) -> None:
    owners, acting = two_owners["owners"], two_owners["acting"]
    ids = _seed_owner_a(client, owners)
    before = _owned_snapshot(owners["A"])
    spec = client.app.openapi()  # type: ignore[attr-defined]

    acting["as"] = owners["B"]
    problems: list[str] = []
    checked = rooted = 0
    for path, method, operation in _routes(spec):
        params = re.findall(r"{(\w+)}", path)
        names_a = [p for p in params if p in ids]
        url = path
        for param in params:
            url = url.replace("{" + param + "}", _path_value(param, ids))
        query = {
            p["name"]: _example(spec, p.get("schema", {}), ids, p["name"])
            for p in operation.get("parameters", [])
            if p.get("in") == "query" and p.get("required")
        }
        kwargs: dict[str, Any] = {"params": query}
        has_body = False
        content = operation.get("requestBody", {}).get("content", {})
        if "application/json" in content:
            has_body = True
            kwargs["json"] = _example(spec, content["application/json"]["schema"], ids)
        elif "multipart/form-data" in content:
            has_body = True
            form = _resolve(spec, content["multipart/form-data"]["schema"])
            data, files = {}, {}
            for prop, prop_schema in form.get("properties", {}).items():
                resolved = _resolve(spec, prop_schema)
                if resolved.get("format") == "binary" or "contentMediaType" in resolved:
                    files[prop] = ("a.txt", b"B's upload", "text/plain")
                elif prop in form.get("required", []):
                    data[prop] = str(_example(spec, prop_schema, ids, prop))
            kwargs.update(data=data, files=files)

        response = client.request(method, url, **kwargs)
        checked += 1
        label = f"{method} {path} -> {response.status_code}"
        if response.status_code >= 500:
            problems.append(f"{label}: server error {response.text[:200]}")
            continue
        body = response.text
        leaked = [marker for marker in MARKERS if marker in body]
        if leaked:
            problems.append(f"{label}: leaked {leaked}")
        if names_a:
            rooted += 1
            allowed = {404} | ({422} if has_body or query else set())
            if response.status_code not in allowed:
                problems.append(f"{label}: expected 404 for owner A's {names_a}")

    assert problems == [], "\n".join(problems)
    assert checked > 100 and rooted > 60, (checked, rooted)

    acting["as"] = owners["A"]
    assert _owned_snapshot(owners["A"]) == before
    own = client.get(f"/courses/{ids['course_id']}")
    assert own.status_code == 200 and "A-secret-course-name" in own.text


def test_lists_show_each_owner_only_their_own(
    client: TestClient, two_owners: dict[str, Any]
) -> None:
    owners, acting = two_owners["owners"], two_owners["acting"]
    ids = _seed_owner_a(client, owners)
    acting["as"] = owners["B"]
    mine = client.post("/courses", json={"name": "B's course"}).json()["course_id"]
    names = [course["name"] for course in client.get("/courses").json()]
    assert names == ["B's course"]
    assert client.get("/assistant/notes").json() in ([], {"notes": []})
    assert client.get(f"/courses/{ids['course_id']}").status_code == 404
    acting["as"] = owners["A"]
    names = [course["name"] for course in client.get("/courses").json()]
    assert names == ["A-secret-course-name"]
    assert client.get(f"/courses/{mine}").status_code == 404


def test_new_rows_take_the_bound_owner() -> None:
    from tests.factories import add_chunk, make_course

    owner = uuid4()
    with bind(_actor(owner)):
        course = make_course("Owned")
        add_chunk(course.course_id, "Passage")
        with connection() as conn:
            for table in ("courses", "sources", "chunks", "locators"):
                owners = {
                    str(row["owner_id"])
                    for row in conn.execute(f"SELECT owner_id FROM {table}")
                    if row["owner_id"] is not None
                }
                assert str(owner) in owners, table
            unowned = {
                table: conn.execute(
                    f"SELECT COUNT(*) AS n FROM {table} WHERE owner_id IS NULL"
                ).fetchone()["n"]
                for table in _owned_tables()
            }
    assert {t: n for t, n in unowned.items() if n} == {}
