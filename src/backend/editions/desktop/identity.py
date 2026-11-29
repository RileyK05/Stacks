"""The desktop's one owner.

A desktop database belongs to one local owner. Its id is created the first
time it's needed and kept in `app_settings`, so every row the tenancy
migration (036) scopes, and every later sync, refers to the same owner.
Signing in to a web account later links this id to the account
(phase 7); it is never taken from a request.
"""

from __future__ import annotations

import json
from uuid import UUID, uuid4

from src.backend.ports.actor import Actor

LOCAL_OWNER_KEY = "identity.local_owner_id"


def local_owner_id() -> UUID:
    """The local owner's id, created on first use. Concurrent first calls
    agree: the insert is conditional and the stored value is what's read."""
    from src.backend.common.db import connection
    from src.backend.common.queries import get

    with connection() as conn:
        conn.execute(
            get("settings", "insert_setting_if_absent"),
            {"key": LOCAL_OWNER_KEY, "value": json.dumps(str(uuid4()))},
        )
        conn.commit()
        row = conn.execute(
            get("settings", "get_setting"), {"key": LOCAL_OWNER_KEY}
        ).fetchone()
    assert row is not None
    return UUID(row["value"])


def local_actor() -> Actor:
    """FastAPI dependency: every desktop request acts for the local owner.
    The app token (`api/deps.py`) has already proven the caller is this
    app's own webview."""
    return Actor(
        owner_id=local_owner_id(), edition="desktop", authenticated_by="app_token"
    )
