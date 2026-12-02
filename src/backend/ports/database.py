"""The database an edition runs on.

Desktop: one SQLite file per local user (`common/db.py`). Rows come back
as plain dicts with UUIDs, aware UTC datetimes and decoded JSON.
"""

from __future__ import annotations

from contextlib import AbstractContextManager
from typing import Any, Protocol


class Database(Protocol):
    def connection(self) -> AbstractContextManager[Any]:
        """A connection for one unit of work, closed on exit. Callers commit
        explicitly and never hold a write transaction across a model call
        or a parse."""
        ...

    def is_busy_error(self, error: BaseException) -> bool:
        """True for a lock or busy timeout worth retrying later."""
        ...

    def is_unique_violation(self, error: BaseException) -> bool:
        """True when a write lost a race on a unique constraint."""
        ...

    def is_missing_table_error(self, error: BaseException) -> bool:
        """True when a query names a table this database doesn't have yet
        (a database from before the migration that adds it)."""
        ...

    def change_token(self, conn: Any) -> tuple[int, ...] | None:
        """A value that changes whenever the data `conn` can see changes (its
        own writes and other connections' commits), for per-connection memos.
        None when the engine can't say cheaply: callers then don't memoize."""
        ...
