"""Postgres behind the `Database` port (phase 3 of docs/plan-v1-goal.md).

The repositories were written against `sqlite3`: `:name` / `?` parameters,
`conn.execute(...).fetchone()`, dict rows, explicit commits. `PgConnection`
offers that same surface over psycopg, so repository code runs unchanged on
both dialects:

- SQL text is translated once per statement: `:name` and `?` placeholders
  become psycopg's, and literal `%` signs are escaped; string literals,
  quoted identifiers, comments and `::` casts are left alone.
- Rows come back as dicts with UUIDs, aware datetimes and decoded JSON,
  exactly what `common/db.py` produces on SQLite.
- Before each statement the bound Actor is written to the session setting
  `stacks.owner_id`, which `current_owner()` and every row-level security
  policy read. With nothing bound it is empty, so RLS shows nothing: the web
  edition fails closed (security rule 5).
- Named queries resolve a Postgres override first (`common/queries/postgres/`).
"""

from __future__ import annotations

import logging
import re
from collections.abc import Iterator, Mapping, Sequence
from contextlib import contextmanager
from pathlib import Path
from typing import Any

from src.backend.ports.actor import bound as bound_actor
from src.backend.ports.actor import in_system_scope
from src.backend.ports.database import Dialect

logger = logging.getLogger(__name__)

MIGRATIONS_DIR = (
    Path(__file__).resolve().parents[2] / "common" / "migrations" / "postgres"
)
_MIGRATION_RE = re.compile(r"^(\d{3})_.+\.sql$")
_BEGIN_RE = re.compile(r"^\s*BEGIN(\s+(IMMEDIATE|EXCLUSIVE|DEFERRED))?\s*;?\s*$", re.I)


_NOW_UTC = re.compile(r"strftime\('%Y-%m-%dT%H:%M:%f000Z',\s*'now'\)")
_INSERT_OR_IGNORE = re.compile(
    r"^((?:\s*--[^\n]*\n)*\s*)INSERT\s+OR\s+IGNORE\s+INTO\b", re.I
)
_RETURNING = re.compile(r"\bRETURNING\b", re.I)


def _group_concat(sql: str) -> str:
    """`group_concat([DISTINCT] expr)` -> `string_agg([DISTINCT] (expr)::text,
    ',')`, found by scanning for the balanced closing parenthesis."""
    out, start = [], 0
    for match in re.finditer(r"\bgroup_concat\(", sql, re.I):
        if match.start() < start:
            continue
        depth, i = 1, match.end()
        while i < len(sql) and depth:
            depth += {"(": 1, ")": -1}.get(sql[i], 0)
            i += 1
        inner = sql[match.end() : i - 1].strip()
        distinct = ""
        if inner.upper().startswith("DISTINCT "):
            distinct, inner = "DISTINCT ", inner[len("DISTINCT ") :]
        out.append(sql[start : match.start()])
        out.append(f"string_agg({distinct}({inner})::text, ',')")
        start = i
    out.append(sql[start:])
    return "".join(out)


def _sqlite_idioms(sql: str) -> str:
    """Rewrite the three SQLite idioms the shared queries use that Postgres
    spells differently, so they don't each need an override (DE-03):
    the project's timestamp expression, `IS [NOT] <number>`, and
    `INSERT OR IGNORE` (Postgres: `ON CONFLICT DO NOTHING`)."""
    sql = _NOW_UTC.sub("now()", sql)
    sql = _group_concat(sql)
    # `window` is reserved in Postgres; the shared queries use it as an alias.
    sql = re.sub(r"\bAS\s+window\b", 'AS "window"', sql)
    sql = re.sub(r"(?<![\w\".])window\.", '"window".', sql)
    # SQLite's `a IS b` / `a IS NOT b` is NULL-safe (in)equality for any
    # operand. Uppercase only (the queries' keyword style), so a lowercase
    # "is" inside a string literal can never be rewritten.
    operand = r"(\d+|:[A-Za-z_]\w*|[A-Za-z_][\w]*(?:\.[A-Za-z_]\w*)?)"
    reserved = r"(?!NULL\b|NOT\b|DISTINCT\b|TRUE\b|FALSE\b)"
    sql = re.sub(rf"\bIS\s+NOT\s+{reserved}{operand}", r"IS DISTINCT FROM \1", sql)
    sql = re.sub(rf"\bIS\s+{reserved}{operand}", r"IS NOT DISTINCT FROM \1", sql)
    if _INSERT_OR_IGNORE.match(sql):
        sql = _INSERT_OR_IGNORE.sub(r"\1INSERT INTO", sql, count=1)
        body = sql.rstrip().rstrip(";")
        returning = _RETURNING.search(body)
        if returning:
            body = (
                body[: returning.start()]
                + "ON CONFLICT DO NOTHING "
                + body[returning.start() :]
            )
        else:
            body += "\nON CONFLICT DO NOTHING"
        sql = body
    return sql


def translate(sql: str, params: Any) -> tuple[str, Any]:
    """`:name` / `?` placeholders -> psycopg's `%(name)s` / `%s`, with every
    literal `%` doubled. Quoted text, comments and `::` casts pass through."""
    sql = _sqlite_idioms(sql)
    out: list[str] = []
    i, n = 0, len(sql)
    while i < n:
        ch = sql[i]
        if ch in ("'", '"'):
            end = i + 1
            while end < n:
                if sql[end] == ch:
                    if end + 1 < n and sql[end + 1] == ch:
                        end += 2
                        continue
                    break
                end += 1
            out.append(sql[i : end + 1].replace("%", "%%"))
            i = end + 1
        elif sql.startswith("--", i):
            end = sql.find("\n", i)
            end = n if end == -1 else end
            out.append(sql[i:end].replace("%", "%%"))
            i = end
        elif ch == ":" and i + 1 < n and sql[i + 1] == ":":
            out.append("::")
            i += 2
        elif ch == ":" and i + 1 < n and (sql[i + 1].isalpha() or sql[i + 1] == "_"):
            match = re.match(r"[A-Za-z_]\w*", sql[i + 1 :])
            assert match is not None
            out.append(f"%({match.group(0)})s")
            i += 1 + match.end()
        elif ch == "?":
            out.append("%s")
            i += 1
        elif ch == "%":
            out.append("%%")
            i += 1
        else:
            out.append(ch)
            i += 1
    return _type_flags("".join(out)), _adapt_params(params)


# A placeholder the translator produced: `%(name)s` or `%s`, never preceded
# by another `%` (string literals only ever contain doubled `%%`).
_PH = r"(?<!%)%(?:\([A-Za-z_]\w*\))?s"


def _type_flags(sql: str) -> str:
    """SQLite lets an untyped parameter stand for a condition or a NULL test;
    Postgres must know its type. Three patterns, all keyed on placeholders:
    `:p IS [NOT] NULL` (any scalar casts to text), and a 0/1 flag used as a
    condition after NOT or WHEN (SQLite stores booleans as integers, and the
    adapter passes them that way)."""
    sql = re.sub(rf"({_PH})(\s+IS\s+(?:NOT\s+)?NULL\b)", r"\1::text\2", sql, flags=re.I)
    sql = re.sub(rf"\bNOT\s+({_PH})", r"NOT (\1::integer <> 0)", sql, flags=re.I)
    sql = re.sub(
        rf"\bWHEN\s+({_PH})\s+THEN\b", r"WHEN (\1::integer <> 0) THEN", sql, flags=re.I
    )
    return sql


def _adapt(value: Any) -> Any:
    # sqlite3 stores booleans in INTEGER columns; Postgres won't cast
    # boolean -> bigint implicitly, so pass what SQLite would have stored.
    if isinstance(value, bool):
        return int(value)
    item = getattr(value, "item", None)
    if item is not None and type(value).__module__ == "numpy":
        return item()
    return value


def _adapt_params(params: Any) -> Any:
    if params is None:
        return None
    if isinstance(params, Mapping):
        return {key: _adapt(value) for key, value in params.items()}
    return [_adapt(value) for value in params]


class PgCursor:
    def __init__(self, cursor: Any) -> None:
        self._cursor = cursor

    @property
    def rowcount(self) -> int:
        return int(self._cursor.rowcount)

    def fetchone(self) -> dict[str, Any] | None:
        if self._cursor.description is None:
            return None
        row = self._cursor.fetchone()
        return None if row is None else dict(row)

    def fetchall(self) -> list[dict[str, Any]]:
        if self._cursor.description is None:
            return []
        return [dict(row) for row in self._cursor.fetchall()]

    def __iter__(self) -> Iterator[dict[str, Any]]:
        return iter(self.fetchall())


_WRITE_RE = re.compile(
    r"^\s*(INSERT|UPDATE|DELETE|MERGE|CREATE|DROP|ALTER|TRUNCATE)\b", re.I
)
_CTE_WRITE_RE = re.compile(r"^\s*WITH\b.*\b(INSERT|UPDATE|DELETE)\b", re.I | re.S)


def _strip_leading_comments(sql: str) -> str:
    return re.sub(r"^(\s*--[^\n]*\n)+", "", sql)


def is_write(sql: str) -> bool:
    body = _strip_leading_comments(sql)
    return bool(_WRITE_RE.match(body) or _CTE_WRITE_RE.match(body))


class PgConnection:
    """The sqlite3.Connection surface the repositories use, over psycopg.

    Transactions behave as Python's sqlite3 does, which `common/db.py`
    documents and the repositories rely on: reads run in autocommit, the
    first write opens a transaction (the psycopg connection is in autocommit
    and this class issues BEGIN), and `in_transaction` is true only while a
    write is pending. So "never hold a write transaction across a model
    call" means the same thing on both dialects."""

    def __init__(self, raw: Any) -> None:
        self._raw = raw
        self._scope: tuple[str, str] | None = None
        self.memo: dict[Any, Any] = {}
        self.total_changes = 0

    def _begin(self) -> None:
        if not self.in_transaction:
            self._raw.execute("BEGIN")

    def _bind_owner(self) -> None:
        actor = bound_actor()
        scope = (
            "" if actor is None else str(actor.owner_id),
            "on" if in_system_scope() else "",
        )
        if scope != self._scope:
            # Session scope (not LOCAL): the settings must survive the
            # caller's own commits within this unit of work.
            self._raw.execute(
                "SELECT set_config('stacks.owner_id', %s, false),"
                " set_config('stacks.system', %s, false)",
                scope,
            )
            self._scope = scope

    def execute(self, sql: str, params: Any = None) -> PgCursor:
        if _BEGIN_RE.match(sql):
            # SQLite code opens its write transaction explicitly (`BEGIN
            # IMMEDIATE` takes the single writer lock up front). Postgres
            # locks rows as they're written, so a plain BEGIN is enough.
            self._begin()
            return PgCursor(self._raw.execute("SELECT 1 WHERE false"))
        self._bind_owner()
        if is_write(sql):
            self._begin()
        text, values = translate(sql, params if params is not None else ())
        cursor = self._raw.execute(text, values if values else None)
        if cursor.description is None and cursor.rowcount > 0:
            self.total_changes += cursor.rowcount
        return PgCursor(cursor)

    def executemany(self, sql: str, seq: Sequence[Any]) -> PgCursor:
        self._bind_owner()
        rows = list(seq)
        if is_write(sql):
            self._begin()
        text, _ = translate(sql, rows[0] if rows else ())
        with self._raw.cursor() as cursor:
            cursor.executemany(text, [_adapt_params(row) for row in rows])
            self.total_changes += max(cursor.rowcount, 0)
        return PgCursor(self._raw.execute("SELECT 1 WHERE false"))

    def executescript(self, script: str) -> None:
        """Like sqlite3: commit any pending transaction, then run the
        script as written."""
        self.commit()
        self._bind_owner()
        self._raw.execute(script)

    def commit(self) -> None:
        if self.in_transaction:
            self._raw.execute("COMMIT")

    def rollback(self) -> None:
        if self.in_transaction:
            self._raw.execute("ROLLBACK")

    def close(self) -> None:
        # Like sqlite3: an uncommitted transaction is rolled back on close.
        try:
            self.rollback()
        finally:
            self._raw.close()

    @property
    def in_transaction(self) -> bool:
        from psycopg.pq import TransactionStatus

        status = self._raw.info.transaction_status
        return bool(status != TransactionStatus.IDLE)


class PostgresDatabase:
    def __init__(self, dsn: str) -> None:
        self._dsn = dsn

    @property
    def dialect(self) -> Dialect:
        return "postgres"

    @contextmanager
    def connection(self) -> Iterator[PgConnection]:
        import psycopg
        from psycopg.rows import dict_row

        raw = psycopg.connect(self._dsn, row_factory=dict_row, autocommit=True)
        conn = PgConnection(raw)
        try:
            yield conn
        finally:
            conn.close()

    def is_busy_error(self, error: BaseException) -> bool:
        import psycopg.errors as pg

        return isinstance(
            error,
            pg.LockNotAvailable | pg.DeadlockDetected | pg.SerializationFailure,
        )

    def is_unique_violation(self, error: BaseException) -> bool:
        import psycopg.errors as pg

        return isinstance(error, pg.UniqueViolation)

    def is_missing_table_error(self, error: BaseException) -> bool:
        import psycopg.errors as pg

        return isinstance(error, pg.UndefinedTable)

    def change_token(self, conn: Any) -> tuple[int, ...] | None:
        # Postgres has no cheap per-connection "has anything committed?"
        # counter, and a READ COMMITTED connection sees other commits at the
        # next statement, so memoizing could serve stale rows. Don't.
        return None


def _pending(done: set[str]) -> list[tuple[str, Path]]:
    """The shared series (twins of SQLite migrations, `NNN_*.sql`), then the
    web-only series (`web/NNN_*.sql`, recorded as `web-NNN`). Web-only
    tables reference only each other, so the two series never interleave."""
    pending = []
    for directory, prefix in ((MIGRATIONS_DIR, ""), (MIGRATIONS_DIR / "web", "web-")):
        for path in sorted(directory.glob("*.sql")):
            match = _MIGRATION_RE.match(path.name)
            if match and prefix + match.group(1) not in done:
                pending.append((prefix + match.group(1), path))
    return pending


def migrate_postgres(dsn: str) -> list[str]:
    """Apply the unapplied Postgres migrations in order, each in its own
    transaction. The shared numbers match the SQLite migrations they mirror
    (036 is the baseline equal to SQLite at 036)."""
    import psycopg

    applied: list[str] = []
    with psycopg.connect(dsn, autocommit=False) as conn:
        conn.execute(
            "CREATE TABLE IF NOT EXISTS schema_migrations ("
            " version text PRIMARY KEY, applied_at timestamptz NOT NULL DEFAULT now())"
        )
        conn.commit()
        done = {row[0] for row in conn.execute("SELECT version FROM schema_migrations")}
        for version, path in _pending(done):
            script = path.read_text(encoding="utf-8")
            # The baseline creates schema_migrations itself.
            script = script.replace(
                "CREATE TABLE schema_migrations (",
                "CREATE TABLE IF NOT EXISTS schema_migrations (",
            )
            with conn.transaction():
                conn.execute(script)
                conn.execute(
                    "INSERT INTO schema_migrations (version) VALUES (%s)",
                    (version,),
                )
            applied.append(version)
    return applied
