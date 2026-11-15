"""`.course` export/import (common/course_archive.py, api/data.py)."""

import gzip
import hashlib
import json
import zipfile
from pathlib import Path
from uuid import UUID, uuid4

import pytest
from fastapi.testclient import TestClient
from src.backend.common import (
    artifacts_repo,
    conversations_repo,
    course_archive,
    courses_repo,
    storage,
)
from src.backend.common.db import connection

NOTES = b"# Eigenvalues\n\nAn eigenvalue scales its eigenvector.\n" * 50
SLIDES = b"plain text notes about orthogonality\n" * 20


def _course_with_sources(client: TestClient) -> str:
    course_id: str = client.post(
        "/courses", json={"name": "Linear Algebra: Fall"}
    ).json()["course_id"]
    for filename, body, mime, kind in (
        ("notes.md", NOTES, "text/markdown", "notes"),
        ("week 2.txt", SLIDES, "text/plain", "slides"),
    ):
        response = client.post(
            f"/courses/{course_id}/sources",
            data={"source_type": kind},
            files={"file": (filename, body, mime)},
        )
        assert response.status_code == 201, response.text
    return course_id


def _import(client: TestClient, path: Path):
    with path.open("rb") as handle:
        return client.post(
            "/courses/import",
            files={"file": ("x.course", handle, "application/zip")},
        )


def _count(table: str) -> int:
    with connection() as conn:
        return conn.execute(f"SELECT COUNT(*) AS n FROM {table}").fetchone()["n"]


def test_export_then_import_round_trips_the_files(client: TestClient) -> None:
    course_id = _course_with_sources(client)
    exported = client.post(f"/courses/{course_id}/export")
    assert exported.status_code == 200, exported.text
    view = exported.json()
    path = Path(view["path"])
    assert path.name == "Linear Algebra_ Fall.course"
    assert view["source_count"] == 2 and path.exists()

    with zipfile.ZipFile(path) as archive:
        manifest = json.loads(archive.read("manifest.json"))
        assert manifest["format"] == "stacks/course"
        assert manifest["format_version"] == 2
        assert "notebook.json" in archive.namelist()
        names = [s["filename"] for s in manifest["sources"]]
        assert names == ["notes.md", "week 2.txt"]
        assert archive.read(manifest["sources"][0]["path"]) == NOTES

    again = client.post(f"/courses/{course_id}/export").json()
    assert Path(again["path"]).name == "Linear Algebra_ Fall (2).course"

    imported = _import(client, path)
    assert imported.status_code == 201, imported.text
    body = imported.json()
    assert body["imported"] == 2 and body["duplicates_skipped"] == 0
    new_id = body["course"]["course_id"]
    assert new_id != course_id and body["course"]["name"] == "Linear Algebra: Fall"
    sources = client.get(f"/courses/{new_id}/sources").json()
    assert sorted((s["filename"], s["source_type"]) for s in sources) == [
        ("notes.md", "notes"),
        ("week 2.txt", "slides"),
    ]
    with connection() as conn:
        queued = conn.execute(
            "SELECT COUNT(*) AS n FROM pending_ingestion WHERE course_id = ?",
            (new_id,),
        ).fetchone()["n"]
    assert queued == 2, "imported sources are re-derived by ingestion"


def test_export_rejects_changed_stored_bytes_without_leaving_an_archive(
    client: TestClient, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    course_id = _course_with_sources(client)
    source = client.get(f"/courses/{course_id}/sources").json()[0]
    path = storage.source_disk_path(UUID(course_id), UUID(source["source_id"]))
    with connection() as conn:
        encoding = conn.execute(
            "SELECT stored_encoding FROM sources WHERE source_id=?",
            (source["source_id"],),
        ).fetchone()["stored_encoding"]
    changed = b"This is a modified copy."
    path.write_bytes(gzip.compress(changed) if encoding == "gzip" else changed)
    export_dir = tmp_path / "exports"
    monkeypatch.setenv("APP_EXPORT_DIR", str(export_dir))
    response = client.post(f"/courses/{course_id}/export")
    assert response.status_code == 409
    assert "differs from the original upload" in response.json()["detail"]
    assert list(export_dir.iterdir()) == []


def test_v2_round_trips_notebook_and_citations(client: TestClient) -> None:
    course_id = _course_with_sources(client)
    source_id = UUID(
        next(
            source["source_id"]
            for source in client.get(f"/courses/{course_id}/sources").json()
            if source["filename"] == "notes.md"
        )
    )
    locator_id, chunk_id, trace_id = uuid4(), uuid4(), uuid4()
    with connection() as conn:
        conn.execute(
            "INSERT INTO locators (locator_id, source_id, locator_type, start, label) "
            "VALUES (?, ?, 'line_range', '0', 'lines 1-3')",
            (locator_id, source_id),
        )
        conn.execute(
            "INSERT INTO chunks (chunk_id, source_id, locator_id, chunk_index, text) "
            "VALUES (?, ?, ?, 0, 'An eigenvalue scales its eigenvector.')",
            (chunk_id, source_id, locator_id),
        )
        conn.execute(
            "INSERT INTO retrieval_traces "
            "(trace_id, course_id, query, retrieved_chunk_ids) VALUES (?, ?, ?, ?)",
            (
                trace_id,
                UUID(course_id),
                "What is an eigenvalue?",
                json.dumps({"chunk_ids": [str(chunk_id)]}),
            ),
        )
        conn.commit()
    conversation = conversations_repo.create(UUID(course_id), "Eigenvalues")
    with connection() as conn:
        conversations_repo.add_turn(
            conn,
            conversation.conversation_id,
            question="What is an eigenvalue?",
            answer="It scales a vector [1].",
            trace_id=trace_id,
            payload={
                "trace_id": str(trace_id),
                "chunk_ids": [str(chunk_id)],
                "workspace": [],
                "withheld": [],
                "model": "local-demo",
            },
        )
        conn.commit()
    artifact = artifacts_repo.create(
        UUID(course_id),
        kind="doc",
        title="Eigenvalue notes",
        content={"markdown": "An eigenvalue scales a vector [1]."},
        sources=[chunk_id],
    )
    artifacts_repo.save(
        UUID(course_id),
        artifact.artifact_id,
        expected_version=1,
        title="Eigenvalue notes",
        content={"markdown": "Revised [1]."},
        sources=[chunk_id],
        author="you",
    )

    path = Path(client.post(f"/courses/{course_id}/export").json()["path"])
    new_id = _import(client, path).json()["course"]["course_id"]
    chats = client.get(f"/courses/{new_id}/conversations").json()
    assert len(chats) == 1 and chats[0]["title"] == "Eigenvalues"
    thread = client.get(
        f"/courses/{new_id}/conversations/{chats[0]['conversation_id']}"
    ).json()
    reply = thread["messages"][1]
    assert reply["text"] == "It scales a vector [1]."
    assert reply["answer"]["model"] == "local-demo"
    cited = client.get(
        f"/courses/{new_id}/traces/{reply['answer']['trace_id']}/citations"
    ).json()
    assert len(cited) == 1
    assert cited[0]["text"] == "An eigenvalue scales its eigenvector."
    assert (
        client.get(
            f"/courses/{new_id}/sources/{cited[0]['source_id']}/chunks/{cited[0]['chunk_id']}"
        ).json()["label"]
        == "lines 1-3"
    )
    artifacts = client.get(f"/courses/{new_id}/artifacts").json()
    assert len(artifacts) == 1 and artifacts[0]["version"] == 2
    artifact_id = artifacts[0]["artifact_id"]
    versions = client.get(f"/courses/{new_id}/artifacts/{artifact_id}/versions").json()
    assert [version["version"] for version in versions] == [2, 1]
    citations = client.get(
        f"/courses/{new_id}/artifacts/{artifact_id}/citations"
    ).json()
    assert citations[0]["citation"]["text"] == "An eigenvalue scales its eigenvector."


def test_export_unknown_course_is_404(client: TestClient) -> None:
    missing = "00000000-0000-0000-0000-000000000000"
    assert client.post(f"/courses/{missing}/export").status_code == 404


def _archive(tmp_path: Path, manifest: object, files: dict[str, bytes]) -> Path:
    path = tmp_path / "crafted.course"
    with zipfile.ZipFile(path, "w") as archive:
        if manifest is not None:
            archive.writestr("manifest.json", json.dumps(manifest))
        for name, data in files.items():
            archive.writestr(name, data)
    return path


def _manifest(**source_overrides: object) -> dict[str, object]:
    source: dict[str, object] = {
        "path": "sources/0001-notes.md",
        "filename": "notes.md",
        "mime_type": "text/markdown",
        "source_type": "notes",
        "sha256": hashlib.sha256(NOTES).hexdigest(),
    }
    source.update(source_overrides)
    return {
        "format": "stacks/course",
        "format_version": 1,
        "name": "Crafted",
        "exported_at": "2026-09-25T00:00:00+00:00",
        "sources": [source],
    }


GOOD_FILES = {"sources/0001-notes.md": NOTES}


@pytest.mark.parametrize(
    ("manifest", "files", "reason"),
    [
        (None, GOOD_FILES, "no manifest"),
        (_manifest(), {}, "missing file"),
        (
            _manifest(path="../evil.md"),
            {"../evil.md": NOTES},
            "unexpected file location",
        ),
        (_manifest(mime_type="application/x-msdownload"), GOOD_FILES, "unsupported"),
        (_manifest(sha256="0" * 64), GOOD_FILES, "checksum"),
        ({**_manifest(), "format_version": 9}, GOOD_FILES, "format version 9"),
    ],
)
def test_import_rejects_bad_archives_and_leaves_nothing(
    client: TestClient,
    tmp_path: Path,
    manifest: object,
    files: dict[str, bytes],
    reason: str,
) -> None:
    response = _import(client, _archive(tmp_path, manifest, files))
    assert response.status_code == 422, response.text
    assert reason in response.json()["detail"]
    assert _count("courses") == 0
    assert _count("sources") == 0
    assert _count("course_memories") == 0, "an aborted import leaves no keepsake"


def test_import_rejects_non_zip(client: TestClient, tmp_path: Path) -> None:
    path = tmp_path / "not.course"
    path.write_bytes(b"hello")
    response = _import(client, path)
    assert response.status_code == 422
    assert "unreadable zip" in response.json()["detail"]


def test_v2_rejects_tampered_notebook_before_creating_course(
    client: TestClient, tmp_path: Path
) -> None:
    manifest = _manifest()
    manifest["format_version"] = 2
    manifest["notebook_sha256"] = "0" * 64
    source = manifest["sources"]
    assert isinstance(source, list)
    source[0]["source_id"] = str(uuid4())
    path = _archive(
        tmp_path,
        manifest,
        {**GOOD_FILES, "notebook.json": b'{"conversations":[]}'},
    )
    response = _import(client, path)
    assert response.status_code == 422
    assert "notebook does not match" in response.json()["detail"]
    assert _count("courses") == 0


def test_import_enforces_the_size_limit(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    real = course_archive.load_lifecycle_policy()
    tight = real.model_copy(update={"max_import_bytes": len(NOTES) - 1})
    monkeypatch.setattr(course_archive, "load_lifecycle_policy", lambda: tight)
    path = _archive(tmp_path, _manifest(), GOOD_FILES)
    with pytest.raises(course_archive.InvalidArchiveError, match="import limit"):
        course_archive.import_course(path)
    assert courses_repo.list_courses() == []


def test_duplicate_files_inside_an_archive_are_skipped(tmp_path: Path) -> None:
    manifest = _manifest()
    sources = manifest["sources"]
    assert isinstance(sources, list)
    sources.append(
        {**sources[0], "path": "sources/0002-copy.md", "filename": "copy.md"}
    )
    path = _archive(tmp_path, manifest, {**GOOD_FILES, "sources/0002-copy.md": NOTES})
    result = course_archive.import_course(path)
    assert (result.imported, result.duplicates_skipped) == (1, 1)


def test_duplicate_file_still_checks_its_manifest_hash(tmp_path: Path) -> None:
    manifest = _manifest()
    sources = manifest["sources"]
    assert isinstance(sources, list)
    sources.append(
        {
            **sources[0],
            "path": "sources/0002-copy.md",
            "filename": "copy.md",
            "sha256": "0" * 64,
        }
    )
    path = _archive(tmp_path, manifest, {**GOOD_FILES, "sources/0002-copy.md": NOTES})
    with pytest.raises(course_archive.InvalidArchiveError, match="checksum"):
        course_archive.import_course(path)
    assert _count("courses") == 0


def test_data_folder_and_reveal_are_scoped(client: TestClient, tmp_path: Path) -> None:
    view = client.get("/settings/data").json()
    assert view["database_bytes"] > 0
    assert view["export_dir"] == str(tmp_path / "exports")
    outside = tmp_path / "elsewhere.txt"
    outside.write_text("x")
    response = client.post("/settings/reveal", json={"path": str(outside)})
    assert response.status_code == 404


def test_data_settings_survive_a_wal_removed_during_size_check(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    original_exists = Path.exists
    original_stat = Path.stat

    def existed(path: Path) -> bool:
        return True if path.name.endswith("-wal") else original_exists(path)

    def disappeared(path: Path, *args: object, **kwargs: object):
        if path.name.endswith("-wal"):
            raise FileNotFoundError(path)
        return original_stat(path, *args, **kwargs)

    monkeypatch.setattr(Path, "exists", existed)
    monkeypatch.setattr(Path, "stat", disappeared)
    response = client.get("/settings/data")
    assert response.status_code == 200
    assert response.json()["database_bytes"] > 0


def test_export_to_an_unwritable_folder_is_a_readable_error(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    course_id = client.post("/courses", json={"name": "Full disk"}).json()["course_id"]

    def full(*args: object, **kwargs: object) -> None:
        raise OSError(28, "No space left on device")

    monkeypatch.setattr("src.backend.common.course_archive.export_course", full)
    response = client.post(f"/courses/{course_id}/export")
    assert response.status_code == 507
    assert "No space left on device" in response.json()["detail"]


def test_learning_round_trip_reopens_same_complete_test_with_remapped_evidence(client):
    from src.backend.common.schemas.learning import PracticeQuestion
    from src.backend.student_model import learning
    from tests.factories import insert_chunk

    old_id = _course_with_sources(client)
    source = UUID(client.get(f"/courses/{old_id}/sources").json()[0]["source_id"])
    chunk = insert_chunk(source, "An eigenvalue scales its eigenvector.")
    chat = conversations_repo.create(UUID(old_id))
    with connection() as conn:
        suite = learning.create_suite(
            conn,
            UUID(old_id),
            "Eigenvalue test",
            [
                PracticeQuestion(
                    prompt="What does an eigenvalue do?",
                    options=["Scales its eigenvector", "Names a room"],
                    answer=0,
                    sources=[1],
                    topic="Eigenvalues",
                    capability="recognition",
                )
            ],
            (chunk,),
            {"trace_id": str(uuid4())},
            "worked_example",
        )
        conversations_repo.add_turn(
            conn,
            chat.conversation_id,
            question="Make a quiz",
            answer="A grounded quiz",
            trace_id=None,
            payload={
                "chunk_ids": [str(chunk)],
                "workspace": [
                    {
                        "type": "quiz",
                        "practice_id": str(suite),
                        "title": "Eigenvalue test",
                        "questions": [
                            q.model_dump()
                            for q in learning.suite(conn, UUID(old_id), suite).questions
                        ],
                    }
                ],
            },
        )
        conn.commit()
    submission = client.post(
        f"/courses/{old_id}/practice/{suite}/runs",
        json={"run_id": str(uuid4()), "answers": [1]},
    )
    assert submission.status_code == 200
    root = client.get("/learning/core").json()
    path = Path(client.post(f"/courses/{old_id}/export").json()["path"])
    imported = _import(client, path)
    assert imported.status_code == 201, imported.text
    new_id = imported.json()["course"]["course_id"]
    view = client.get(f"/courses/{new_id}/learning").json()
    run = view["runs"][0]
    assert run["answers"] == [1] and run["results"] == [False]
    assert run["suite_id"] != str(suite)
    reopened = client.get(f"/courses/{new_id}/practice/{run['suite_id']}").json()
    assert reopened["latest_run"]["run_id"] == run["run_id"]
    new_sources = {
        s["source_id"] for s in client.get(f"/courses/{new_id}/sources").json()
    }
    assert reopened["suite"]["evidence"][0]["source_id"] in new_sources
    assert reopened["suite"]["evidence"][0]["chunk_id"] != str(chunk)
    assert client.get("/learning/core").json() == root
    with connection() as conn:
        messages = conn.execute(
            "SELECT payload FROM messages WHERE conversation_id IN "
            "(SELECT conversation_id FROM conversations WHERE course_id = ?)",
            (UUID(new_id),),
        ).fetchall()
        quiz = next(
            r["payload"]["workspace"][0]
            for r in messages
            if r["payload"].get("workspace")
        )
        assert quiz["practice_id"] == run["suite_id"]
