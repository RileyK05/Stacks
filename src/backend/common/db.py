"""The single database seam: one SQLite file per local user.

Every connection is configured identically here — nothing else in the
codebase opens the database:

- `foreign_keys=ON` (SQLite's default is OFF: cascades and FK checks
  silently do nothing without it), WAL journaling, and a generous busy
  timeout so the ingestion worker and API requests queue on the single
  writer lock instead of failing.
- Transactions begin lazily as `BEGIN IMMEDIATE` on the first write
  (`isolation_level="IMMEDIATE"`): the writer lock is taken up front, so a
  read-then-write transaction can never deadlock on lock upgrade. Reads
  outside a transaction run in autocommit. Callers commit explicitly, as
  before. Keep write transactions short — never hold one across a model
  call.
- Declared column types decode on read: UUID → uuid.UUID, TIMESTAMP →
  aware UTC datetime, JSON → Python value. UUIDs and datetimes adapt on
  write. Rows come back as plain dicts.
"""

from __future__ import annotations

import json
import sqlite3
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from uuid import UUID

from src.backend.common.config import get_settings
from src.backend.ports.actor import bound as bound_actor

LOCAL_OWNER_KEY = "identity.local_owner_id"
DEVICE_ID_KEY = "identity.device_id"

# The local owner never changes for a database file (linking a web account
# in phase 7 re-owns rows and clears this cache), so it is read once per
# file rather than on every connection.
_LOCAL_OWNERS: dict[str, str] = {}

Connection = sqlite3.Connection


class AppConnection(sqlite3.Connection):
    """The app's connections: a plain sqlite3 connection plus `memo`, a place
    for values derived from the database that one request reads repeatedly
    (student_model/inspection.targets). It dies with the connection."""

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        self.memo: dict[Any, Any] = {}


BUSY_TIMEOUT_SECONDS = 30.0

# Fixed-width UTC ISO-8601 with microseconds. Must match the schema's
# DEFAULT expression (strftime('%Y-%m-%dT%H:%M:%f000Z', 'now')) so every
# stored timestamp sorts lexicographically in time order.
_TIMESTAMP_FORMAT = "%Y-%m-%dT%H:%M:%S.%fZ"


def format_timestamp(value: datetime) -> str:
    if value.tzinfo is None:
        value = value.replace(tzinfo=UTC)
    return value.astimezone(UTC).strftime(_TIMESTAMP_FORMAT)


def utc_now() -> datetime:
    return datetime.now(UTC)


def _parse_timestamp(raw: bytes) -> datetime:
    parsed = datetime.fromisoformat(raw.decode())
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=UTC)


def _parse_uuid(raw: bytes) -> UUID:
    return UUID(raw.decode())


def _parse_json(raw: bytes) -> Any:
    return json.loads(raw)


sqlite3.register_adapter(UUID, str)
sqlite3.register_adapter(datetime, format_timestamp)
sqlite3.register_converter("UUID", _parse_uuid)
sqlite3.register_converter("TIMESTAMP", _parse_timestamp)
sqlite3.register_converter("JSON", _parse_json)


def _dict_row(cursor: sqlite3.Cursor, row: tuple[Any, ...]) -> dict[str, Any]:
    columns = cursor.description
    return {column[0]: value for column, value in zip(columns, row, strict=True)}


def database_path() -> Path:
    return Path(get_settings().database_path)


def connect(path: Path | None = None) -> Connection:
    """Open a configured connection to the app database."""
    target = path or database_path()
    target.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(
        target,
        timeout=BUSY_TIMEOUT_SECONDS,
        detect_types=sqlite3.PARSE_DECLTYPES,
        isolation_level="IMMEDIATE",
        check_same_thread=False,
        factory=AppConnection,
    )
    conn.row_factory = _dict_row
    conn.execute("PRAGMA foreign_keys = ON")
    conn.execute("PRAGMA journal_mode = WAL")
    conn.execute("PRAGMA synchronous = NORMAL")
    # now_utc() is the SQL-side twin of utc_now(): queries use it instead
    # of CURRENT_TIMESTAMP so SQL-written and Python-written timestamps
    # share one format.
    conn.create_function(
        "now_utc", 0, lambda: format_timestamp(utc_now()), deterministic=False
    )
    # current_owner() is the SQL face of the bound Actor (ports/actor.py):
    # owner-checked lookups and cross-root queries filter on it, and the
    # tenancy triggers (migration 036) stamp it on new rows. With nothing
    # bound (desktop requests, background work) it is the local owner.
    local_owner = _local_owner(conn, str(target))

    def current_owner() -> str | None:
        actor = bound_actor()
        if actor is not None:
            return str(actor.owner_id)
        return local_owner or _LOCAL_OWNERS.get(str(target))

    conn.create_function("current_owner", 0, current_owner, deterministic=False)
    return conn


def _local_owner(conn: Connection, key: str) -> str | None:
    cached = _LOCAL_OWNERS.get(key)
    if cached is not None:
        return cached
    try:
        row = conn.execute(
            "SELECT value FROM app_settings WHERE key = ?", (LOCAL_OWNER_KEY,)
        ).fetchone()
    except sqlite3.OperationalError:
        return None  # a database the migrations haven't created yet
    if row is None:
        return None
    _LOCAL_OWNERS[key] = str(row["value"])
    return _LOCAL_OWNERS[key]


def cached_local_owner() -> str | None:
    """The configured database's local owner, if it has been read already."""
    return _LOCAL_OWNERS.get(str(database_path()))


def remember_local_owner(owner_id: str) -> None:
    _LOCAL_OWNERS[str(database_path())] = owner_id


def without_owner(row: dict[str, Any]) -> dict[str, Any]:
    """A row as a record model or a portable export sees it. `owner_id` is
    tenancy plumbing (migration 036): queries filter on it, but records
    never carry it, and an exported course must belong to whoever imports
    it rather than to whoever exported it."""
    return {key: value for key, value in row.items() if key != "owner_id"}


def forget_local_owner(path: Path | None = None) -> None:
    """Drop the cached local owner of `path` (all files when None): after a
    restore, or when sign-in re-owns the database."""
    if path is None:
        _LOCAL_OWNERS.clear()
    else:
        _LOCAL_OWNERS.pop(str(path), None)


@contextmanager
def connection() -> Iterator[Connection]:
    """Yield a connection to the active edition's database and close it on
    exit. An uncommitted transaction is rolled back on close. On SQLite (the
    desktop) it is this module's own configured connection; on Postgres it
    is the web edition's `PgConnection`, which offers the same surface."""
    from src.backend import ports

    database = ports.database()
    if database.dialect != "sqlite":
        with database.connection() as conn:
            yield conn
        return
    with sqlite_connection() as conn:
        yield conn


@contextmanager
def sqlite_connection() -> Iterator[Connection]:
    """The desktop's SQLite connection (what `connection()` yields there)."""
    conn = connect()
    try:
        yield conn
    finally:
        conn.close()


def json_ids(ids: Any) -> str:
    """Encode a collection of ids for `IN (SELECT value FROM json_each(:ids))`
    — SQLite's stand-in for Postgres `= ANY(:ids)`."""
    return json.dumps([str(item) for item in ids])
