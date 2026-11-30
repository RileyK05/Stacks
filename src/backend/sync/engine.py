"""The sync engine: reading changes, checking them, applying them (phase 7).

Hub and spoke (docs/plan-dual-edition.md, "Sync"). The web database is the
hub and orders every change by its change-log sequence; each desktop keeps
its full SQLite copy and works offline. A round is push, then pull:

- **push** (`collect_push` on the desktop, `apply_push` on the hub): the
  desktop's change log since its last acknowledged sequence, compacted to
  one change per row, each carrying the row as it is now;
- **pull** (`collect_pull` on the hub, `apply_pull` on the desktop): the
  account's changes on the hub since the desktop's server cursor, except
  the ones that desktop sent itself.

State travels, not diffs: a change says "this row now looks like this" (or
"this row is gone"), so replaying one is harmless and batches are
idempotent.

**Security (rule 14).** The hub never trusts a pushed owner. Before
applying anything it checks, in the system scope so it can see every
account's rows: a pushed key that already exists belongs to the actor;
every foreign key a row carries points at a row the actor owns (on the hub
or earlier in the same batch); a row's `course_id` names the actor's
course. One failure rejects the whole batch and nothing is written. Rows
are then written in the actor's own scope with `owner_id` set to the
actor, so row-level security checks every write again. Column names come
only from the live schema, never from the payload.

**Conflicts.**
- Rows keyed by fresh UUIDs (messages, reviews, observations) never
  collide, so concurrent inserts merge as a union.
- A versioned record's version is never edited. Two devices writing the
  same version number wrote two versions, so the hub renumbers the later
  one and sends it back to both: both survive.
- Anything else is last-writer-wins per row by the change's clock (the
  device's change-log time, ties broken by device id). A pull doesn't
  overwrite a row the desktop changed more recently and hasn't pushed yet.
- Deletes travel as deletes; foreign keys cascade on each side.
"""

from __future__ import annotations

import base64
import json
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import datetime
from typing import Any
from uuid import UUID

from src.backend import ports
from src.backend.common.db import format_timestamp
from src.backend.ports.actor import system_scope
from src.backend.sync import tables


class SyncRejectedError(ValueError):
    """A pushed batch failed a check; nothing was applied."""


@dataclass(frozen=True)
class Column:
    name: str
    kind: str  # 'json' | 'bytes' | 'uuid' | 'timestamp' | 'other'
    writable: bool


@dataclass(frozen=True)
class ForeignKey:
    column: str
    table: str
    ref_column: str


_COLUMNS: dict[tuple[str, str], dict[str, Column]] = {}
_FKS: dict[tuple[str, str], tuple[ForeignKey, ...]] = {}


def _dialect() -> str:
    return ports.database().dialect


def columns(conn: Any, table: str) -> dict[str, Column]:
    """The table's columns from the live schema (cached per dialect)."""
    cache_key = (_dialect(), table)
    if cache_key in _COLUMNS:
        return _COLUMNS[cache_key]
    found: dict[str, Column] = {}
    if cache_key[0] == "sqlite":
        for row in conn.execute(f"PRAGMA table_info({_ident(table)})").fetchall():
            decl = str(row["type"] or "").upper()
            kind = {"JSON": "json", "BLOB": "bytes", "UUID": "uuid"}.get(decl, "other")
            if decl == "TIMESTAMP":
                kind = "timestamp"
            found[row["name"]] = Column(row["name"], kind, True)
    else:
        rows = conn.execute(
            "SELECT column_name, data_type, is_generated"
            " FROM information_schema.columns"
            " WHERE table_schema = 'public' AND table_name = :table",
            {"table": table},
        ).fetchall()
        for row in rows:
            data_type = str(row["data_type"])
            kind = {
                "jsonb": "json",
                "json": "json",
                "bytea": "bytes",
                "uuid": "uuid",
                "timestamp with time zone": "timestamp",
            }.get(data_type, "other")
            writable = str(row["is_generated"]) != "ALWAYS"
            found[row["column_name"]] = Column(row["column_name"], kind, writable)
    if not found:
        raise SyncRejectedError(f"unknown table {table}")
    _COLUMNS[cache_key] = found
    return found


def foreign_keys(conn: Any, table: str) -> tuple[ForeignKey, ...]:
    cache_key = (_dialect(), table)
    if cache_key in _FKS:
        return _FKS[cache_key]
    if cache_key[0] == "sqlite":
        rows = conn.execute(f"PRAGMA foreign_key_list({_ident(table)})").fetchall()
        found = tuple(
            ForeignKey(row["from"], row["table"], row["to"] or "") for row in rows
        )
    else:
        rows = conn.execute(
            "SELECT kcu.column_name, ccu.table_name AS ref_table,"
            " ccu.column_name AS ref_column"
            " FROM information_schema.table_constraints tc"
            " JOIN information_schema.key_column_usage kcu"
            "   ON tc.constraint_name = kcu.constraint_name"
            "  AND tc.table_schema = kcu.table_schema"
            " JOIN information_schema.constraint_column_usage ccu"
            "   ON ccu.constraint_name = tc.constraint_name"
            "  AND ccu.table_schema = tc.table_schema"
            " WHERE tc.constraint_type = 'FOREIGN KEY'"
            "   AND tc.table_schema = 'public' AND tc.table_name = :table",
            {"table": table},
        ).fetchall()
        found = tuple(
            ForeignKey(row["column_name"], row["ref_table"], row["ref_column"])
            for row in rows
        )
    _FKS[cache_key] = found
    return found


def _ident(name: str) -> str:
    """An identifier from the schema or the table catalog, quoted. Never a
    payload value: callers only pass names they looked up."""
    if not name.replace("_", "").isalnum():
        raise SyncRejectedError(f"bad identifier {name!r}")
    return f'"{name}"'


# --- values on the wire ------------------------------------------------------


def encode_value(value: Any, kind: str) -> Any:
    if value is None:
        return None
    if kind == "json":
        return {"$j": json.loads(value) if isinstance(value, str) else value}
    if isinstance(value, (bytes, bytearray, memoryview)):
        return {"$b": base64.b64encode(bytes(value)).decode("ascii")}
    if isinstance(value, UUID):
        return str(value)
    if isinstance(value, datetime):
        return format_timestamp(value)
    if isinstance(value, bool):
        return int(value)
    return value


def decode_value(value: Any, kind: str) -> Any:
    if value is None:
        return None
    if isinstance(value, dict):
        if "$b" in value:
            return base64.b64decode(value["$b"])
        if "$j" in value:
            return json.dumps(value["$j"])
        raise SyncRejectedError("bad value")
    if kind == "json":
        raise SyncRejectedError("bad value")
    if isinstance(value, list):
        raise SyncRejectedError("bad value")
    return value


def encode_row(conn: Any, table: str, row: dict[str, Any]) -> dict[str, Any]:
    cols = columns(conn, table)
    skip = tables.LOCAL_COLUMNS.get(table, frozenset()) | {"owner_id"}
    return {
        name: encode_value(value, cols[name].kind)
        for name, value in row.items()
        if name in cols and name not in skip
    }


def _key_values(conn: Any, table: str, row: dict[str, Any]) -> list[Any]:
    cols = columns(conn, table)
    return [encode_value(row[k], cols[k].kind) for k in tables.KEYS[table]]


def _where_key(table: str) -> str:
    return " AND ".join(
        f"{_ident(k)} = :k{i}" for i, k in enumerate(tables.KEYS[table])
    )


def _key_params(key: list[Any]) -> dict[str, Any]:
    return {f"k{i}": value for i, value in enumerate(key)}


def read_row(conn: Any, table: str, key: list[Any]) -> dict[str, Any] | None:
    row = conn.execute(
        f"SELECT * FROM {_ident(table)} WHERE {_where_key(table)}", _key_params(key)
    ).fetchone()
    return dict(row) if row is not None else None


def _write_row(conn: Any, table: str, row: dict[str, Any], owner: str) -> None:
    """Insert or update by key; other columns keep their local values."""
    cols = columns(conn, table)
    values = {
        name: decode_value(value, cols[name].kind)
        for name, value in row.items()
        if name in cols and cols[name].writable
    }
    values["owner_id"] = owner
    names = list(values)
    keys = tables.KEYS[table]
    updates = [n for n in names if n not in keys]
    placeholders = ", ".join(f":c{i}" for i in range(len(names)))
    sql = (
        f"INSERT INTO {_ident(table)} ({', '.join(_ident(n) for n in names)})"
        f" VALUES ({placeholders})"
        f" ON CONFLICT ({', '.join(_ident(k) for k in keys)}) DO "
        + (
            "UPDATE SET "
            + ", ".join(f"{_ident(n)} = excluded.{_ident(n)}" for n in updates)
            if updates
            else "NOTHING"
        )
    )
    conn.execute(sql, {f"c{i}": values[n] for i, n in enumerate(names)})


def _delete_row(conn: Any, table: str, key: list[Any]) -> None:
    conn.execute(
        f"DELETE FROM {_ident(table)} WHERE {_where_key(table)}", _key_params(key)
    )


# --- change logs -------------------------------------------------------------


@dataclass
class _Entry:
    table: str
    key: list[Any]
    op: str
    clock: str
    device: str


def _compact(entries: Iterable[_Entry]) -> list[_Entry]:
    """One entry per row, at its first position (so parents stay before
    children) with its last op and clock (the row's latest state)."""
    order: dict[tuple[str, str], _Entry] = {}
    for entry in entries:
        ident = (entry.table, json.dumps(entry.key))
        if ident in order:
            first = order[ident]
            first.op, first.clock, first.device = entry.op, entry.clock, entry.device
        else:
            order[ident] = entry
    return list(order.values())


def _clock(value: Any) -> str:
    return format_timestamp(value) if isinstance(value, datetime) else str(value)


def _log_entries(rows: Iterable[dict[str, Any]]) -> list[_Entry]:
    found = []
    for row in rows:
        key = row["row_key"]
        if isinstance(key, str):
            key = json.loads(key)
        found.append(
            _Entry(
                row["table_name"],
                list(key),
                row["op"],
                _clock(row["changed_at"]),
                str(row["device_id"]),
            )
        )
    return found


def course_of(
    conn: Any,
    table: str,
    row: dict[str, Any],
    batch: dict[tuple[str, str, str], dict[str, Any]] | None = None,
) -> str | None:
    """The course a row belongs to, following `tables.PARENT` (rows earlier
    in the same batch count, so a new course's children resolve)."""
    seen = 0
    while seen < 6:
        seen += 1
        if table == "courses":
            return str(row["course_id"])
        if "course_id" in row and row["course_id"] is not None:
            return str(row["course_id"])
        if table not in tables.PARENT:
            return None
        column, parent = tables.PARENT[table]
        value = row.get(column)
        if value is None:
            return None
        value = str(value)
        found = (batch or {}).get((parent, column, value))
        if found is None:
            found_row = conn.execute(
                f"SELECT * FROM {_ident(parent)} WHERE {_ident(column)} = :v",
                {"v": value},
            ).fetchone()
            if found_row is None:
                return None
            found = dict(found_row)
        table, row = parent, found
    return None


# --- the desktop side --------------------------------------------------------


def collect_push(
    conn: Any, since: int, courses: set[str], *, limit: int = 500
) -> tuple[list[dict[str, Any]], int]:
    """The desktop's changes after `since` for its cloud-synced courses, and
    the last sequence read (acknowledged once the hub accepts the batch).
    Changes in other courses are read past: a course switched on later is
    sent whole (`snapshot_course`)."""
    rows = conn.execute(
        "SELECT seq, table_name, row_key, op, changed_at, device_id FROM change_log"
        " WHERE seq > :since ORDER BY seq LIMIT :limit",
        {"since": since, "limit": limit},
    ).fetchall()
    if not rows:
        return [], since
    last = int(rows[-1]["seq"])
    changes: list[dict[str, Any]] = []
    for entry in _compact(_log_entries(rows)):
        if not tables.synced(entry.table):
            continue
        row = None if entry.op == "delete" else read_row(conn, entry.table, entry.key)
        if row is None:
            changes.append(
                {
                    "table": entry.table,
                    "key": entry.key,
                    "op": "delete",
                    "clock": entry.clock,
                }
            )
            continue
        if course_of(conn, entry.table, row) not in courses:
            continue
        changes.append(
            {
                "table": entry.table,
                "key": entry.key,
                "op": "upsert",
                "row": encode_row(conn, entry.table, row),
                "clock": entry.clock,
            }
        )
    return changes, last


def pending_clocks(conn: Any, since: int) -> dict[tuple[str, str], str]:
    """Rows this desktop changed after its last acknowledged push, with the
    clock of their latest change."""
    rows = conn.execute(
        "SELECT table_name, row_key, changed_at FROM change_log WHERE seq > :since",
        {"since": since},
    ).fetchall()
    found: dict[tuple[str, str], str] = {}
    for row in rows:
        key = row["row_key"]
        key = json.loads(key) if isinstance(key, str) else key
        found[(row["table_name"], json.dumps(key))] = _clock(row["changed_at"])
    return found


def apply_pull(
    conn: Any,
    changes: list[dict[str, Any]],
    owner: str,
    pending: dict[tuple[str, str], str],
) -> list[str]:
    """Apply the hub's changes to this desktop without logging them again
    (they'd echo back to the hub). Returns the courses that arrived, which
    are cloud-synced by definition. The caller commits."""
    linked = conn.execute(
        "SELECT value FROM app_settings WHERE key = 'sync.linked'"
    ).fetchone()
    conn.execute("BEGIN IMMEDIATE")
    conn.execute("PRAGMA defer_foreign_keys = ON")
    conn.execute("DELETE FROM app_settings WHERE key = 'sync.linked'")
    arrived = []
    for change in changes:
        table = change["table"]
        if not tables.synced(table):
            continue
        key = list(change["key"])
        local_clock = pending.get((table, json.dumps(key)))
        if local_clock is not None and local_clock > change["clock"]:
            continue  # changed here since; this desktop's version goes up next
        if change["op"] == "delete":
            _delete_row(conn, table, key)
        else:
            _write_row(conn, table, change["row"], owner)
            if table == "courses":
                arrived.append(str(key[0]))
    if linked is not None:
        value = linked["value"]
        conn.execute(
            "INSERT INTO app_settings (key, value) VALUES ('sync.linked', :v)",
            {"v": value if isinstance(value, str) else json.dumps(value)},
        )
    return arrived


def _course_filter(table: str) -> str:
    """SQL selecting a table's rows in course `:course`."""
    if table == "courses" or table not in tables.PARENT:
        return "course_id = :course"
    column, parent = tables.PARENT[table]
    return (
        f"{_ident(column)} IN (SELECT {_ident(column)} FROM {_ident(parent)}"
        f" WHERE {_course_filter(parent)})"
    )


def snapshot_course(conn: Any, course_id: str, device_id: str) -> int:
    """Log every row of a course as an insert, so switching cloud sync on
    sends the whole course next round. Rows written before the desktop was
    linked aren't in the change log otherwise. The caller commits."""
    total = 0
    for table in tables.ORDER:
        keys = ", ".join(_ident(k) for k in tables.KEYS[table])
        cursor = conn.execute(
            "INSERT INTO change_log (table_name, row_key, op, owner_id, device_id)"
            f" SELECT :table, json_array({keys}), 'insert', owner_id, :device"
            f" FROM {_ident(table)} WHERE {_course_filter(table)} ORDER BY rowid",
            {"table": table, "device": device_id, "course": course_id},
        )
        total += max(cursor.rowcount, 0)
    return total


# --- the hub side ------------------------------------------------------------


def _validate(conn: Any, change: Any) -> None:
    if not isinstance(change, dict):
        raise SyncRejectedError("bad change")
    table = change.get("table")
    if not isinstance(table, str) or not tables.synced(table):
        raise SyncRejectedError(f"table {table!r} does not sync")
    key = change.get("key")
    if not isinstance(key, list) or len(key) != len(tables.KEYS[table]):
        raise SyncRejectedError(f"bad key for {table}")
    if any(isinstance(part, (dict, list)) or part is None for part in key):
        raise SyncRejectedError(f"bad key for {table}")
    if change.get("op") not in ("upsert", "delete"):
        raise SyncRejectedError("bad op")
    if not isinstance(change.get("clock"), str):
        raise SyncRejectedError("bad clock")
    try:
        datetime.fromisoformat(change["clock"].replace("Z", "+00:00"))
    except ValueError as err:
        raise SyncRejectedError("bad clock") from err
    if change["op"] == "upsert":
        row = change.get("row")
        if not isinstance(row, dict):
            raise SyncRejectedError("bad row")
        cols = columns(conn, table)
        unknown = [
            name
            for name in row
            if name not in cols
            or name == "owner_id"
            or name in tables.LOCAL_COLUMNS.get(table, frozenset())
        ]
        if unknown:
            raise SyncRejectedError(f"{table} has no syncable column {unknown[0]!r}")
        for i, name in enumerate(tables.KEYS[table]):
            if name not in row or str(row[name]) != str(key[i]):
                raise SyncRejectedError(f"{table} row disagrees with its key")


def check_ownership(conn: Any, owner: str, changes: list[dict[str, Any]]) -> None:
    """Rule 14: every key and every reference in the batch is the actor's.
    Reads in the system scope so another account's rows are visible (and
    refused) rather than hidden."""
    batch: dict[tuple[str, str, str], dict[str, Any]] = {}
    with system_scope():
        for change in changes:
            table, key = change["table"], change["key"]
            existing = read_row(conn, table, key)
            if existing is not None and str(existing["owner_id"]) != owner:
                raise SyncRejectedError(f"{table} {key} belongs to another account")
            if change["op"] == "delete":
                continue
            row = change["row"]
            for fk in foreign_keys(conn, table):
                value = row.get(fk.column)
                if value is None or isinstance(value, dict):
                    continue
                if (fk.table, fk.ref_column, str(value)) in batch:
                    continue
                ref = conn.execute(
                    f"SELECT owner_id FROM {_ident(fk.table)}"
                    f" WHERE {_ident(fk.ref_column)} = :v",
                    {"v": value},
                ).fetchone()
                if ref is None or str(ref["owner_id"]) != owner:
                    raise SyncRejectedError(
                        f"{table}.{fk.column} points at a row this account doesn't own"
                    )
            course = row.get("course_id")
            if (
                course is not None
                and table != "courses"
                and ("courses", "course_id", str(course)) not in batch
            ):
                ref = conn.execute(
                    "SELECT owner_id FROM courses WHERE course_id = :v",
                    {"v": course},
                ).fetchone()
                if ref is None or str(ref["owner_id"]) != owner:
                    raise SyncRejectedError(
                        f"{table} names a course this account doesn't own"
                    )
            for column in {k for k in row if k.endswith("_id")}:
                if row[column] is not None and not isinstance(row[column], dict):
                    batch[(table, column, str(row[column]))] = row


def _latest(conn: Any, table: str, key: list[Any]) -> dict[str, Any] | None:
    row: dict[str, Any] | None = conn.execute(
        "SELECT changed_at, device_id FROM change_log"
        " WHERE table_name = :table AND row_key = CAST(:key AS jsonb)"
        " ORDER BY seq DESC LIMIT 1",
        {"table": table, "key": json.dumps(key)},
    ).fetchone()
    return row


def _newer(clock: str, device: str, than: dict[str, Any]) -> bool:
    theirs = (_clock(than["changed_at"]), str(than["device_id"]))
    return (clock, device) >= theirs


def apply_push(
    conn: Any, owner: str, device_id: str, changes: list[dict[str, Any]]
) -> dict[str, Any]:
    """Check, then apply, a desktop's batch on the hub in one transaction.
    Returns what happened; the caller records it under the batch id and
    commits."""
    for change in changes:
        _validate(conn, change)
    check_ownership(conn, owner, changes)
    conn.execute("BEGIN")
    applied = skipped = renumbered = 0
    need_blobs: list[str] = []
    for change in changes:
        table, key = change["table"], list(change["key"])
        conn.execute(
            "SELECT set_config('stacks.device', :d, true),"
            " set_config('stacks.clock', :c, true)",
            {"d": device_id, "c": change["clock"]},
        )
        latest = _latest(conn, table, key)
        if (
            latest is not None
            and str(latest["device_id"]) != device_id
            and not _newer(change["clock"], device_id, latest)
            and table not in tables.VERSIONED
        ):
            skipped += 1  # the hub has a newer version; the desktop pulls it
            continue
        if change["op"] == "delete":
            _delete_row(conn, table, key)
            applied += 1
            continue
        row = dict(change["row"])
        existing = read_row(conn, table, key)
        if table in tables.VERSIONED and existing is not None:
            if encode_row(conn, table, existing) | {"created_at": None} == row | {
                "created_at": None
            }:
                applied += 1
                continue
            row = _renumber(conn, table, row)
            # The renumbered version goes back to the sender too.
            conn.execute("SELECT set_config('stacks.device', 'server', true)")
            renumbered += 1
        if table == "sources" and existing is None:
            ports.costs().check_storage(
                course_id=UUID(str(row["course_id"])),
                incoming_bytes=int(row.get("size_bytes") or 0),
            )
        _write_row(conn, table, row, owner)
        if table == "sources":
            stored = read_row(conn, table, key)
            if stored is not None and stored.get("uri") is None:
                need_blobs.append(str(key[0]))
        applied += 1
    return {
        "applied": applied,
        "skipped": skipped,
        "renumbered": renumbered,
        "need_blobs": need_blobs,
    }


def _renumber(conn: Any, table: str, row: dict[str, Any]) -> dict[str, Any]:
    version_col = tables.VERSIONED[table]
    parent_col = next(k for k in tables.KEYS[table] if k != version_col)
    top = conn.execute(
        f"SELECT MAX({_ident(version_col)}) AS top FROM {_ident(table)}"
        f" WHERE {_ident(parent_col)} = :p",
        {"p": row[parent_col]},
    ).fetchone()
    return row | {version_col: int(top["top"] or 0) + 1}


def collect_pull(
    conn: Any, since: int, device_id: str, *, limit: int = 500
) -> dict[str, Any]:
    """The account's hub changes after `since` that `device_id` didn't send,
    as rows as they are now. Row-level security limits it to the actor."""
    rows = conn.execute(
        "SELECT seq, table_name, row_key, op, changed_at, device_id FROM change_log"
        " WHERE seq > :since ORDER BY seq LIMIT :limit",
        {"since": since, "limit": limit},
    ).fetchall()
    cursor = int(rows[-1]["seq"]) if rows else since
    entries = [e for e in _log_entries(rows) if e.device != device_id]
    changes: list[dict[str, Any]] = []
    for entry in _compact(entries):
        if not tables.synced(entry.table):
            continue
        row = None if entry.op == "delete" else read_row(conn, entry.table, entry.key)
        if row is None:
            changes.append(
                {
                    "table": entry.table,
                    "key": entry.key,
                    "op": "delete",
                    "clock": entry.clock,
                }
            )
        else:
            changes.append(
                {
                    "table": entry.table,
                    "key": _key_values(conn, entry.table, row),
                    "op": "upsert",
                    "row": encode_row(conn, entry.table, row),
                    "clock": entry.clock,
                }
            )
    return {"changes": changes, "cursor": cursor, "more": len(rows) == limit}
