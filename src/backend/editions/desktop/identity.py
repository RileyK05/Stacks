"""The desktop's one owner.

A desktop database belongs to one local owner. Its id is created once,
by migration 036 or on first use here, and kept in `app_settings`, so every
row the tenancy migration scopes, and every later sync, refers to the same
owner. Signing in to a web account later links this id to the account
(phase 7); it is never taken from a request.
"""

from __future__ import annotations

import json
from uuid import UUID, uuid4

from fastapi import Request
from src.backend.ports.actor import Actor

LOCAL_OWNER_KEY = "identity.local_owner_id"


def local_owner_id() -> UUID:
    """The local owner's id, created on first use. Concurrent first calls
    agree: the insert is conditional and the stored value is what's read.
    After the first read the id comes from the per-file cache in
    `common/db.py`, so a request costs no extra query."""
    from src.backend.common import db
    from src.backend.common.queries import get

    cached = db.cached_local_owner()
    if cached is not None:
        return UUID(cached)
    with db.connection() as conn:
        row = conn.execute(
            get("settings", "get_setting"), {"key": LOCAL_OWNER_KEY}
        ).fetchone()
        if row is None:
            conn.execute(
                get("settings", "insert_setting_if_absent"),
                {"key": LOCAL_OWNER_KEY, "value": json.dumps(str(uuid4()))},
            )
            conn.commit()
            row = conn.execute(
                get("settings", "get_setting"), {"key": LOCAL_OWNER_KEY}
            ).fetchone()
    assert row is not None
    db.remember_local_owner(str(row["value"]))
    return UUID(row["value"])


def local_actor(request: Request | None = None) -> Actor:
    """Every desktop request acts for the local owner. The app token
    (`api/deps.py`) has already proven the caller is this app's own
    webview."""
    del request
    return Actor(
        owner_id=local_owner_id(), edition="desktop", authenticated_by="app_token"
    )
