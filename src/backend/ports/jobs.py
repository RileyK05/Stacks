"""Background work: ingestion and the services that run beside the API.

Desktop runs every service in-process, started by the app's lifespan. The
web edition runs ingestion in a separate worker process fed by a
Postgres-backed queue, so a slow parse never blocks a web request.
"""

from __future__ import annotations

import asyncio
from collections.abc import Callable, Coroutine
from typing import Any, Protocol

Service = Callable[[asyncio.Event], Coroutine[Any, Any, None]]


class JobRunner(Protocol):
    def wake(self) -> None:
        """New work was queued: start a pass now instead of at the next
        poll. Safe to call from any thread; a no-op when nothing runs."""
        ...

    def services(self) -> list[Service]:
        """Long-running loops to start with the app. Each runs until its
        stop event is set."""
        ...
