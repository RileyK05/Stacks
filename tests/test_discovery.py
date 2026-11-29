from __future__ import annotations

from datetime import date, timedelta
from uuid import UUID, uuid4

import pytest
from fastapi.testclient import TestClient
from src.backend.common.db import connection

# Runs on both dialects: SQLite and the web edition's Postgres (phase 3).
pytestmark = pytest.mark.usefixtures("dialect")


def _course(client: TestClient, name: str = "Cell Biology") -> str:
    response = client.post("/courses", json={"name": name})
    assert response.status_code == 201, response.text
    return str(response.json()["course_id"])


def _upload(client: TestClient, course_id: str, filename: str) -> str:
    response = client.post(
        f"/courses/{course_id}/sources",
        data={"source_type": "notes"},
        files={"file": (filename, b"mitochondria notes", "text/plain")},
    )
    assert response.status_code == 201, response.text
    return str(response.json()["source_id"])


def _seed_library(client: TestClient) -> tuple[str, str, str, str]:
    course_id = _course(client)
    source_id = _upload(client, course_id, "mitochondria-reading.txt")

    artifact = client.post(
        f"/courses/{course_id}/artifacts",
        json={
            "kind": "doc",
            "title": "Cell energy study guide",
            "content": {"markdown": "Mitochondria make ATP through respiration."},
        },
    )
    assert artifact.status_code == 201, artifact.text
    artifact_id = str(artifact.json()["artifact_id"])

    chat = client.post(
        f"/courses/{course_id}/conversations", json={"title": "Mitochondria questions"}
    )
    assert chat.status_code == 201, chat.text
    chat_id = str(chat.json()["conversation_id"])

    due = (date.today() + timedelta(days=3)).isoformat()
    assessment = client.post(
        f"/courses/{course_id}/assessments",
        json={
            "title": "Lab report on respiration",
            "kind": "assignment",
            "due_date": due,
        },
    )
    assert assessment.status_code == 201, assessment.text

    thread = client.post("/assistant/threads", json={})
    assert thread.status_code == 201, thread.text
    thread_id = str(thread.json()["thread_id"])
    renamed = client.patch(
        f"/assistant/threads/{thread_id}", json={"title": "Exam strategy"}
    )
    assert renamed.status_code == 200, renamed.text

    note = client.post("/assistant/notes", json={"text": "Study best in the morning"})
    assert note.status_code == 201, note.text

    return course_id, source_id, artifact_id, chat_id


def test_overview_summarizes_the_local_library(client: TestClient) -> None:
    empty = client.get("/overview").json()
    assert empty["counts"]["courses"] == 0
    assert empty["courses"] == []
    assert empty["upcoming"] == []

    course_id, _source_id, _artifact_id, _chat_id = _seed_library(client)
    overview = client.get("/overview").json()
    counts = overview["counts"]
    assert counts["courses"] == 1
    assert (counts["sources"], counts["artifacts"], counts["chats"]) == (1, 1, 1)
    assert (counts["assistant_threads"], counts["notes"]) == (1, 1)
    assert counts["assessments_open"] == 1

    course = overview["courses"][0]
    assert course["course_id"] == course_id
    assert (course["source_count"], course["artifact_count"], course["chat_count"]) == (
        1,
        1,
        1,
    )
    assert course["indexed_source_count"] == 0
    assert course["next_due"] == (date.today() + timedelta(days=3)).isoformat()
    assert course["last_activity_at"] is not None

    assert [item["title"] for item in overview["upcoming"]] == [
        "Lab report on respiration"
    ]
    assert overview["upcoming"][0]["course_name"] == "Cell Biology"
    assert overview["recent_chats"][0]["title"] == "Mitochondria questions"
    assert overview["recent_artifacts"][0]["title"] == "Cell energy study guide"
    assert overview["recent_threads"][0]["title"] == "Exam strategy"


def test_search_finds_each_kind_and_keeps_where_it_lives(client: TestClient) -> None:
    course_id, source_id, artifact_id, chat_id = _seed_library(client)

    response = client.get("/search", params={"q": "mitochondria"})
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["query"] == "mitochondria"
    by_kind = {hit["kind"]: hit for hit in body["results"]}
    assert set(by_kind) == {"source", "chat", "artifact"}
    assert by_kind["source"]["target_id"] == source_id
    assert by_kind["chat"]["target_id"] == chat_id
    assert by_kind["artifact"]["target_id"] == artifact_id
    assert by_kind["chat"]["course_name"] == "Cell Biology"
    assert "ATP" in by_kind["artifact"]["snippet"]

    titled = client.get("/search", params={"q": "cell"}).json()["results"]
    kinds = {hit["kind"] for hit in titled}
    assert "course" in kinds
    assert "artifact" in kinds

    assessment = client.get("/search", params={"q": "lab report"}).json()["results"]
    assert [hit["kind"] for hit in assessment] == ["assessment"]
    assert assessment[0]["course_id"] == course_id

    assistant = client.get("/search", params={"q": "strategy"}).json()["results"]
    assert [hit["kind"] for hit in assistant] == ["assistant"]

    note = client.get("/search", params={"q": "morning"}).json()["results"]
    assert [hit["kind"] for hit in note] == ["note"]


def test_search_is_case_insensitive_and_ignores_the_trash(client: TestClient) -> None:
    course_id, _source_id, _artifact_id, _chat_id = _seed_library(client)
    upper = client.get("/search", params={"q": "MITOCHONDRIA"})
    assert upper.status_code == 200
    assert {hit["kind"] for hit in upper.json()["results"]} >= {"chat", "artifact"}

    blank = client.get("/search", params={"q": "   "})
    assert blank.status_code == 200
    assert blank.json() == {"query": "", "results": []}

    client.delete(f"/courses/{course_id}")
    gone = client.get("/search", params={"q": "mitochondria"}).json()["results"]
    assert [hit["kind"] for hit in gone] == []


def test_search_limit_applies_to_each_kind(client: TestClient) -> None:
    course_id = _course(client, "Search limits")
    for number in range(4):
        created = client.post(
            f"/courses/{course_id}/conversations",
            json={"title": f"Photosynthesis {number}"},
        )
        assert created.status_code == 201, created.text

    results = client.get("/search", params={"q": "photosynthesis", "limit": 2}).json()
    chats = [hit for hit in results["results"] if hit["kind"] == "chat"]
    assert len(chats) == 2
    assert all(UUID(hit["course_id"]) == UUID(course_id) for hit in chats)


def test_search_finds_one_passage_per_file_at_the_earliest_match(
    client: TestClient,
) -> None:
    course_id = _course(client, "Marine biology")
    uploaded = client.post(
        f"/courses/{course_id}/sources",
        data={"source_type": "notes"},
        files={"file": ("lecture-notes.txt", b"coral notes", "text/plain")},
    )
    assert uploaded.status_code == 201, uploaded.text
    source_id = UUID(uploaded.json()["source_id"])

    with connection() as conn:
        locator_id = uuid4()
        conn.execute(
            "INSERT INTO locators (locator_id, source_id, locator_type, start, label) "
            "VALUES (?, ?, 'page', '1', 'Page 1')",
            (locator_id, source_id),
        )
        first_chunk = uuid4()
        second_chunk = uuid4()
        conn.execute(
            "INSERT INTO chunks (chunk_id, source_id, locator_id, chunk_index, text) "
            "VALUES (?, ?, ?, 0, ?)",
            (first_chunk, source_id, locator_id, "Coral reefs support many species."),
        )
        conn.execute(
            "INSERT INTO chunks (chunk_id, source_id, locator_id, chunk_index, text) "
            "VALUES (?, ?, ?, 1, ?)",
            (
                second_chunk,
                source_id,
                locator_id,
                "Coral bleaching happens when the water warms.",
            ),
        )
        conn.execute(
            "UPDATE sources SET status = 'indexed' WHERE source_id = ?", (source_id,)
        )
        conn.commit()

    body = client.get("/search", params={"q": "bleaching"}).json()
    passages = [hit for hit in body["results"] if hit["kind"] == "passage"]
    assert len(passages) == 1
    passage = passages[0]
    assert passage["target_id"] == str(second_chunk)
    assert passage["source_id"] == str(source_id)
    assert passage["course_id"] == course_id
    assert passage["course_name"] == "Marine biology"
    assert passage["title"] == "lecture-notes.txt"
    assert "warms" in passage["snippet"]

    client.delete(f"/courses/{course_id}")
    gone = client.get("/search", params={"q": "bleaching"}).json()["results"]
    assert [hit for hit in gone if hit["kind"] == "passage"] == []
