"""Linking a desktop to a web account, and the desktop's sync state (phase 7).

A desktop that never signs in has one local owner and logs nothing extra
(migration 036). Signing in links it:

1. Every local row is re-owned to the account id in one transaction, so
   the desktop's data and the account's data share one owner. This is the
   same whether the account is new (nothing on the hub yet) or already has
   data from the web or another desktop: rows are keyed by UUIDs, so the
   two sets merge on the next pull.
2. `identity.local_owner_id` becomes the account id, so new rows (stamped
   by `current_owner()`) belong to it too.
3. `sync.linked` is set, which turns the change-log triggers on. Rows that
   existed before aren't in the log; switching a course to cloud sync
   snapshots it (`engine.snapshot_course`).

Sync state lives in `app_settings` (device-local, never synced):
`sync.linked` (account id, email, server), `sync.push_cursor` (last change
the hub accepted), `sync.pull_cursor` (last hub change applied),
`sync.courses` (cloud-synced course ids; off by default, DE-04),
`sync.local_only` (courses the hub refused, and why), `sync.offered`
(whether the first-sign-in course choice was shown).
"""

from __future__ import annotations

import json
from typing import Any
from uuid import uuid4

from src.backend.common import db
from src.backend.common.queries import get
from src.backend.sync import engine

LINKED = "sync.linked"
PUSH_CURSOR = "sync.push_cursor"
PULL_CURSOR = "sync.pull_cursor"
COURSES = "sync.courses"
LOCAL_ONLY = "sync.local_only"
OFFERED = "sync.offered"
DEVICE = "identity.device_id"
OWNER = "identity.local_owner_id"

_STATE_KEYS = (LINKED, PUSH_CURSOR, PULL_CURSOR, COURSES, LOCAL_ONLY, OFFERED)


def setting(conn: Any, key: str, default: Any = None) -> Any:
    row = conn.execute(get("settings", "get_setting"), {"key": key}).fetchone()
    if row is None:
        return default
    # The column is declared JSON: both dialects hand it over decoded.
    return row["value"]


def put(conn: Any, key: str, value: Any) -> None:
    conn.execute(
        get("settings", "put_setting"), {"key": key, "value": json.dumps(value)}
    )


def owned_tables(conn: Any) -> list[str]:
    names = [
        row["name"]
        for row in conn.execute(
            "SELECT name FROM sqlite_master WHERE type = 'table'"
            " AND name NOT LIKE 'sqlite_%'"
        ).fetchall()
    ]
    return [
        name
        for name in names
        if any(
            col["name"] == "owner_id"
            for col in conn.execute(f'PRAGMA table_info("{name}")').fetchall()
        )
    ]


def link(conn: Any, account_id: str, email: str, server: str) -> None:
    """Re-own every local row to the account and start logging, in one
    transaction (the caller commits). Linking again to the same account is
    harmless; linking to another account first requires `unlink`."""
    current = setting(conn, LINKED)
    if current is not None and current.get("account_id") != account_id:
        raise ValueError("this desktop is linked to another account; sign out first")
    old = str(setting(conn, OWNER))
    conn.execute("BEGIN IMMEDIATE")
    if old != account_id:
        for table in owned_tables(conn):
            conn.execute(
                f'UPDATE "{table}" SET owner_id = :new WHERE owner_id IS NOT :new',
                {"new": account_id},
            )
        put(conn, OWNER, account_id)
    if current is None:
        # A fresh device id: a restored backup or a copied data folder would
        # otherwise share one with another install, and each would skip the
        # other's changes as its own. Nothing was logged under the old id.
        put(conn, DEVICE, str(uuid4()))
        put(conn, PUSH_CURSOR, _last_seq(conn))
        put(conn, PULL_CURSOR, 0)
        put(conn, COURSES, [])
        put(conn, LOCAL_ONLY, {})
        put(conn, OFFERED, False)
    put(conn, LINKED, {"account_id": account_id, "email": email, "server": server})
    db.forget_local_owner()


def unlink(conn: Any) -> None:
    """Stop syncing: drop the sync state and the change log (nothing is
    logged while unlinked). Local data stays, owned by the account id, and
    a later sign-in to the same account picks up where it left off."""
    conn.execute("BEGIN IMMEDIATE")
    for key in _STATE_KEYS:
        conn.execute(get("settings", "delete_setting"), {"key": key})
    conn.execute("DELETE FROM change_log")
    conn.execute("DELETE FROM tombstones")


def _last_seq(conn: Any) -> int:
    row = conn.execute("SELECT MAX(seq) AS seq FROM change_log").fetchone()
    return int(row["seq"] or 0)


def set_course(conn: Any, course_id: str, cloud: bool) -> None:
    """Switch a course's cloud sync. On, the whole course is snapshotted
    into the change log; off, it simply stops being sent (nothing is
    deleted on either side). The caller commits."""
    courses = set(setting(conn, COURSES, []))
    local_only = dict(setting(conn, LOCAL_ONLY, {}))
    if cloud and course_id not in courses:
        courses.add(course_id)
        local_only.pop(course_id, None)
        engine.snapshot_course(conn, course_id, str(setting(conn, DEVICE)))
    elif not cloud:
        courses.discard(course_id)
    put(conn, COURSES, sorted(courses))
    put(conn, LOCAL_ONLY, local_only)
