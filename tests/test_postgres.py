"""The web edition's Postgres adapter (phase 3 of docs/plan-v1-goal.md).

- The SQL translator keeps the shared SQLite queries runnable on Postgres.
- A static guard: every named query, as Postgres would run it (its override,
  or the shared text after the translator's idiom pass), is free of
  SQLite-only constructs; desktop-only query files are exempt.
- Every SQLite migration after the 036 baseline has a Postgres twin.
- Row-level security is the second layer of tenant isolation: raw SQL that
  skips every application check still sees only the bound owner's rows, and
  can't write rows for anyone else (security rule 5).
- Query ordering contracts hold on both dialects.
"""

from __future__ import annotations

import re
from pathlib import Path
from uuid import UUID, uuid4

import pytest
from src.backend.common.queries import QUERIES_DIR, load, load_postgres
from src.backend.editions.web.postgres import MIGRATIONS_DIR, is_write, translate
from src.backend.ports.actor import Actor, bind
from tests.conftest import needs_postgres

# Files whose queries only the desktop runs (its SQLite backups).
DESKTOP_ONLY_QUERY_FILES = {"backups"}

# Constructs Postgres can't run and the translator doesn't rewrite.
SQLITE_ONLY = [
    r"\bjson_group_array\(",
    r"\bjson_group_object\(",
    r"\bjson_extract\(",
    r"\bjson_object\(",
    r"\bjson_set\(",
    r"\bjson_type\(",
    r"\bjson_quote\(",
    r"\bjson_valid\(",
    r"\bstrftime\(",
    r"\bjulianday\(",
    r"\bdatetime\(",
    r"\bINSERT\s+OR\s+(REPLACE|ABORT|FAIL|ROLLBACK)\b",
    r"\bMATCH\b",
    r"\bbm25\(",
    r"\browid\b",
    r"\bsqlite_master\b",
    r"\bpragma_\w+",
    r"\bPRAGMA\b",
    r"\bGLOB\b",
    r"\brandomblob\(",
    r"\bgroup_concat\(",
]


def _effective_postgres_queries() -> dict[str, str]:
    from src.backend.editions.web.postgres import _sqlite_idioms

    effective = {}
    for path in sorted(QUERIES_DIR.glob("*.sql")):
        name = path.stem
        if name in DESKTOP_ONLY_QUERY_FILES:
            continue
        overrides = load_postgres(name)
        for block, sql in load(name).items():
            body = overrides.get(block, sql)
            code = "\n".join(
                line for line in body.splitlines() if not line.strip().startswith("--")
            )
            effective[f"{name}:{block}"] = _sqlite_idioms(code)
    return effective


def test_every_query_postgres_runs_is_free_of_sqlite_only_constructs() -> None:
    problems = []
    for where, sql in _effective_postgres_queries().items():
        found = [p for p in SQLITE_ONLY if re.search(p, sql)]
        if found:
            problems.append(f"{where}: {found}")
    assert problems == [], (
        "add a Postgres override in common/queries/postgres/:\n" + "\n".join(problems)
    )


def test_every_override_replaces_a_shared_query() -> None:
    for path in (QUERIES_DIR / "postgres").glob("*.sql"):
        assert (QUERIES_DIR / path.name).is_file(), path.name
        assert load_postgres(path.stem), path.name


def test_every_migration_after_the_baseline_has_a_postgres_twin() -> None:
    from src.backend.common.migrate import MIGRATIONS_DIR as SQLITE_DIR

    sqlite_versions = {
        p.name[:3] for p in SQLITE_DIR.glob("*.sql") if p.name[:3].isdigit()
    }
    postgres_versions = {p.name[:3] for p in MIGRATIONS_DIR.glob("*.sql")}
    later = {v for v in sqlite_versions if int(v) > 36}
    assert "036" in postgres_versions
    assert later <= postgres_versions, sorted(later - postgres_versions)


@pytest.mark.parametrize(
    ("sql", "expected"),
    [
        ("SELECT * FROM t WHERE a = :a", "SELECT * FROM t WHERE a = %(a)s"),
        ("SELECT ? , ?", "SELECT %s , %s"),
        (
            "SELECT a::text FROM t WHERE b LIKE 'x%'",
            "SELECT a::text FROM t WHERE b LIKE 'x%%'",
        ),
        (
            "SELECT ':not_a_param', 'it''s' -- 100% :nope",
            "SELECT ':not_a_param', 'it''s' -- 100%% :nope",
        ),
        ("SELECT 1 WHERE :ids IS NULL", "SELECT 1 WHERE %(ids)s::text IS NULL"),
        ("SELECT 1 WHERE NOT :flag", "SELECT 1 WHERE NOT (%(flag)s::integer <> 0)"),
        (
            "SELECT CASE WHEN :c THEN 1 END",
            "SELECT CASE WHEN (%(c)s::integer <> 0) THEN 1 END",
        ),
        (
            "SELECT 1 WHERE a IS b.c AND d IS NOT 1",
            "SELECT 1 WHERE a IS NOT DISTINCT FROM b.c AND d IS DISTINCT FROM 1",
        ),
        (
            "SELECT 1 WHERE a IS NULL AND b IS NOT NULL",
            "SELECT 1 WHERE a IS NULL AND b IS NOT NULL",
        ),
        ("SELECT 'what is love'", "SELECT 'what is love'"),
        (
            "SELECT w.x FROM passage_windows AS window JOIN y ON window.id = y.id",
            'SELECT w.x FROM passage_windows AS "window" JOIN y ON "window".id = y.id',
        ),
        (
            "UPDATE t SET at = strftime('%Y-%m-%dT%H:%M:%f000Z', 'now')",
            "UPDATE t SET at = now()",
        ),
    ],
)
def test_the_translator(sql: str, expected: str) -> None:
    assert translate(sql, {"a": 1})[0] == expected


def test_insert_or_ignore_and_group_concat_are_rewritten() -> None:
    text, _ = translate("-- note\nINSERT OR IGNORE INTO t(a) VALUES (:a)", {"a": 1})
    assert text.endswith("ON CONFLICT DO NOTHING") and "OR IGNORE" not in text
    text, _ = translate("INSERT OR IGNORE INTO t(a) VALUES (:a) RETURNING a", {"a": 1})
    assert "ON CONFLICT DO NOTHING RETURNING a" in text
    text, _ = translate("SELECT group_concat(DISTINCT a || f(b)) FROM t", ())
    assert text == "SELECT string_agg(DISTINCT (a || f(b))::text, ',') FROM t"


def test_booleans_are_passed_as_sqlite_stored_them() -> None:
    assert translate("SELECT ?", (True,))[1] == [1]
    assert translate("SELECT :x", {"x": False})[1] == {"x": 0}


def test_only_writes_open_a_transaction() -> None:
    assert is_write("INSERT INTO t VALUES (1)")
    assert is_write("-- comment\nUPDATE t SET a = 1")
    assert is_write("WITH x AS (SELECT 1) DELETE FROM t")
    assert not is_write("SELECT * FROM t")
    assert not is_write("WITH x AS (SELECT 1) SELECT * FROM x")


# --- against a real Postgres -------------------------------------------------


@pytest.fixture
def postgres(dialect: str) -> str:
    if dialect != "postgres":
        pytest.skip("Postgres-only")
    return dialect


def _actor(owner: UUID) -> Actor:
    return Actor(owner_id=owner, edition="web", authenticated_by="session")


def _owned_tables(conn) -> list[str]:
    return [
        row["name"]
        for row in conn.execute(
            "SELECT table_name AS name FROM information_schema.columns"
            " WHERE table_schema = 'public' AND column_name = 'owner_id'"
        )
    ]


@needs_postgres
def test_every_owner_scoped_table_forces_row_level_security(postgres: str) -> None:
    from src.backend.common.db import connection

    with connection() as conn:
        tables = _owned_tables(conn)
        unforced = conn.execute(
            "SELECT relname FROM pg_class WHERE relname = ANY(?)"
            " AND relkind = 'r' AND NOT (relrowsecurity AND relforcerowsecurity)",
            (tables,),
        ).fetchall()
        superuser = conn.execute(
            "SELECT rolsuper FROM pg_roles WHERE rolname = current_user"
        ).fetchone()
    assert len(tables) >= 45
    assert unforced == []
    # A superuser would bypass every policy, and these tests would prove nothing.
    assert superuser["rolsuper"] is False


@needs_postgres
def test_raw_sql_sees_only_the_bound_owners_rows(postgres: str) -> None:
    from src.backend.common.db import connection
    from tests.factories import add_chunk, make_course

    a, b = uuid4(), uuid4()
    with bind(_actor(a)):
        course = make_course("A's course")
        add_chunk(course.course_id, "A's passage")
    with bind(_actor(b)), connection() as conn:
        seen = {
            table: conn.execute(f"SELECT COUNT(*) AS n FROM {table}").fetchone()["n"]
            for table in _owned_tables(conn)
        }
    # No WHERE clause anywhere: row-level security alone hides A's rows.
    assert {table: n for table, n in seen.items() if n} == {}
    with bind(_actor(a)), connection() as conn:
        assert conn.execute("SELECT COUNT(*) AS n FROM chunks").fetchone()["n"] == 1


@needs_postgres
def test_nothing_bound_sees_nothing_and_writes_nothing(postgres: str) -> None:
    import psycopg
    from tests.conftest import PG_DSN
    from tests.factories import make_course

    with bind(_actor(uuid4())):
        make_course("Somebody's")
    assert PG_DSN is not None
    with psycopg.connect(PG_DSN) as raw:
        assert raw.execute("SELECT COUNT(*) FROM courses").fetchone()[0] == 0
        with pytest.raises(psycopg.errors.Error):
            raw.execute(
                "INSERT INTO courses (course_id, name) VALUES (%s, 'x')", (uuid4(),)
            )


@needs_postgres
def test_a_row_cannot_be_written_for_another_owner(postgres: str) -> None:
    import psycopg
    from src.backend.common.db import connection

    a, b = uuid4(), uuid4()
    with bind(_actor(a)), connection() as conn:
        with pytest.raises(psycopg.errors.InsufficientPrivilege):
            conn.execute(
                "INSERT INTO courses (course_id, name, owner_id) VALUES (?, 'x', ?)",
                (uuid4(), str(b)),
            )
        conn.rollback()
        course = uuid4()
        conn.execute(
            "INSERT INTO courses (course_id, name) VALUES (?, 'mine')", (course,)
        )
        conn.commit()
        with pytest.raises(psycopg.errors.InsufficientPrivilege):
            conn.execute(
                "UPDATE courses SET owner_id = ? WHERE course_id = ?", (str(b), course)
            )


pytestmark = pytest.mark.usefixtures("dialect")


def test_citations_come_back_in_the_order_they_were_asked_for() -> None:
    import json

    from src.backend.common.db import connection
    from src.backend.common.queries import get
    from tests.factories import add_chunk, make_course

    course = make_course("Order")
    chunks = [add_chunk(course.course_id, f"Passage {i}") for i in range(12)]
    asked = list(reversed(chunks))
    with connection() as conn:
        rows = conn.execute(
            get("retrieval_traces", "chunks_with_locators_by_ids"),
            {"chunk_ids": json.dumps([str(c) for c in asked])},
        ).fetchall()
    assert [row["chunk_id"] for row in rows] == asked


_ = Path  # keep the import for type checkers when the module is read alone
