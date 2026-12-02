"""Migration 036: owners on every row (and 038, which removed sync).

Existing data survives the upgrade untouched and owned by the local owner;
new rows take the bound owner; immutable passage containers stay immutable
apart from the one-time owner stamp. 036/037 also added a change log,
tombstones and sync triggers; 038 removes them with the web edition.
"""

from __future__ import annotations

import json
import sqlite3
from pathlib import Path
from uuid import UUID, uuid4

import pytest
from src.backend.common import migrate as migrations
from src.backend.common.db import connect, connection


def _upgrade_to(path: Path, last: int, monkeypatch: pytest.MonkeyPatch) -> None:
    pending = migrations._pending_migrations
    with monkeypatch.context() as scope:
        scope.setattr(
            migrations,
            "_pending_migrations",
            lambda: [(v, p) for v, p in pending() if int(v) <= last],
        )
        migrations.migrate(path)


def _seed_pre_tenancy(conn: sqlite3.Connection) -> dict[str, UUID]:
    ids = {
        name: uuid4()
        for name in (
            "course",
            "source",
            "locator",
            "chunk",
            "container",
            "conversation",
            "message",
            "thread",
            "note",
            "ledger",
        )
    }
    conn.execute(
        "INSERT INTO courses (course_id, name) VALUES (?, 'Linear Algebra')",
        (ids["course"],),
    )
    conn.execute(
        "INSERT INTO sources (source_id, course_id, filename, mime_type,"
        " source_type, uri, file_hash) VALUES (?, ?, 'notes.txt', 'text/plain',"
        " 'notes', 'raw/x.bin', ?)",
        (ids["source"], ids["course"], "f" * 64),
    )
    conn.execute(
        "INSERT INTO locators (locator_id, source_id, locator_type, start,"
        " end_value, label) VALUES (?, ?, 'page', '1', '1', 'page 1')",
        (ids["locator"], ids["source"]),
    )
    conn.execute(
        "INSERT INTO passage_containers (container_id, source_id, revision,"
        " parent_id, title, level, char_start, char_end, origin)"
        " VALUES (?, ?, 'r1', NULL, 'Chapter 1', 1, 0, 40, 'source')",
        (ids["container"], ids["source"]),
    )
    conn.execute(
        "INSERT INTO chunks (chunk_id, source_id, locator_id, chunk_index, text)"
        " VALUES (?, ?, ?, 0, 'Eigenvalues scale eigenvectors.')",
        (ids["chunk"], ids["source"], ids["locator"]),
    )
    conn.execute(
        "INSERT INTO conversations (conversation_id, course_id, title)"
        " VALUES (?, ?, 'Week 1')",
        (ids["conversation"], ids["course"]),
    )
    conn.execute(
        "INSERT INTO messages (message_id, conversation_id, seq, role, text)"
        " VALUES (?, ?, 1, 'user', 'What is an eigenvalue?')",
        (ids["message"], ids["conversation"]),
    )
    conn.execute(
        "INSERT INTO assistant_threads (thread_id, title) VALUES (?, 'Planning')",
        (ids["thread"],),
    )
    conn.execute(
        "INSERT INTO assistant_notes (note_id, text, course_id, origin)"
        " VALUES (?, 'Exam on Friday', ?, 'student')",
        (ids["note"], ids["course"]),
    )
    conn.execute(
        "INSERT INTO usage_ledger (ledger_id, course_id, course_label, task,"
        " provider, model, input_tokens, output_tokens, is_local)"
        " VALUES (?, ?, 'Linear Algebra', 'tutor_answer', 'local', 'm', 3, 4, 1)",
        (ids["ledger"], ids["course"]),
    )
    conn.commit()
    return ids


def _tables(conn: sqlite3.Connection) -> list[str]:
    return [
        row["name"]
        for row in conn.execute(
            "SELECT name FROM sqlite_master WHERE type = 'table'"
            " AND name NOT LIKE 'sqlite_%' AND name NOT LIKE '%_fts%'"
            " AND sql NOT LIKE 'CREATE VIRTUAL%'"
        )
    ]


def _contents(conn: sqlite3.Connection, tables: list[str]) -> dict[str, list[str]]:
    contents = {}
    for table in tables:
        columns = [
            row["name"]
            for row in conn.execute(f"PRAGMA table_info({table})")
            if row["name"] != "owner_id"
        ]
        rows = conn.execute(
            f"SELECT {', '.join(columns)} FROM {table} ORDER BY rowid"
        ).fetchall()
        contents[table] = [json.dumps(dict(row), default=str) for row in rows]
    return contents


def test_upgrade_keeps_every_row_and_gives_it_the_local_owner(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = tmp_path / "pre-tenancy.db"
    _upgrade_to(path, 35, monkeypatch)
    conn = connect(path)
    try:
        _seed_pre_tenancy(conn)
        # app_settings gains the two identity rows (checked below); every other
        # table must come through the upgrade row for row.
        tables = [
            t for t in _tables(conn) if t not in ("schema_migrations", "app_settings")
        ]
        before = _contents(conn, tables)
    finally:
        conn.close()

    assert migrations.migrate(path) == ["036", "037", "038"]

    conn = connect(path)
    try:
        assert _contents(conn, tables) == before
        owner = conn.execute(
            "SELECT value FROM app_settings WHERE key = 'identity.local_owner_id'"
        ).fetchone()["value"]
        device = conn.execute(
            "SELECT value FROM app_settings WHERE key = 'identity.device_id'"
        ).fetchone()["value"]
        assert UUID(owner) and UUID(device) and owner != device
        for table in tables:
            owners = {
                str(row["owner_id"])
                for row in conn.execute(f"SELECT owner_id FROM {table}")
            }
            assert owners <= {owner}, table
        sync_objects = conn.execute(
            "SELECT name FROM sqlite_master WHERE name IN ('change_log', 'tombstones')"
            " OR sql LIKE '%change_log%' OR sql LIKE '%tombstones%'"
        ).fetchall()
        assert sync_objects == []
    finally:
        conn.close()


def test_an_owner_created_before_the_migration_is_kept(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = tmp_path / "early-owner.db"
    _upgrade_to(path, 35, monkeypatch)
    early = str(uuid4())
    conn = connect(path)
    try:
        conn.execute(
            "INSERT INTO app_settings (key, value)"
            " VALUES ('identity.local_owner_id', ?)",
            (json.dumps(early),),
        )
        conn.execute(
            "INSERT INTO courses (course_id, name) VALUES (?, 'C')", (uuid4(),)
        )
        conn.commit()
    finally:
        conn.close()
    migrations.migrate(path)
    conn = connect(path)
    try:
        assert {
            str(r["owner_id"]) for r in conn.execute("SELECT owner_id FROM courses")
        } == {early}
    finally:
        conn.close()


def test_passage_containers_stay_immutable_apart_from_the_owner_stamp() -> None:
    from tests.factories import make_course

    course = make_course("Immutable")
    source, container = uuid4(), uuid4()
    with connection() as conn:
        conn.execute(
            "INSERT INTO sources (source_id, course_id, filename, mime_type,"
            " source_type, uri, file_hash) VALUES (?, ?, 'a.txt', 'text/plain',"
            " 'notes', 'raw/a.bin', ?)",
            (source, course.course_id, "e" * 64),
        )
        conn.execute(
            "INSERT INTO passage_containers (container_id, source_id, revision,"
            " parent_id, title, level, char_start, char_end, origin)"
            " VALUES (?, ?, 'r1', NULL, 'Intro', 1, 0, 10, 'source')",
            (container, source),
        )
        conn.commit()
        stamped = conn.execute(
            "SELECT owner_id FROM passage_containers WHERE container_id = ?",
            (container,),
        ).fetchone()["owner_id"]
        assert stamped is not None
        for statement in (
            "UPDATE passage_containers SET title = 'Edited' WHERE container_id = ?",
            "UPDATE passage_containers SET owner_id = NULL WHERE container_id = ?",
        ):
            with pytest.raises(
                sqlite3.IntegrityError, match="replace passage containers"
            ):
                conn.execute(statement, (container,))
            conn.rollback()
