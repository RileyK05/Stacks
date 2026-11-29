"""Who a request or job acts for.

Every owner-scoped read and write is filtered by `Actor.owner_id`
(security rule 5). On desktop there is one owner per database: the local
owner, created once and kept in `app_settings`. On web it is the signed-in
account. The actor always comes from the server side (the app token, a
session, a verified bearer token), never from a value the client sends.

The actor is *bound* for the duration of a request or job (`bind`), and
every database connection exposes the bound owner to SQL as
`current_owner()`. Owner-checked lookups and cross-root queries filter on
it, and new rows take their `owner_id` from it, so neither can be
forgotten at a call site.
"""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
from typing import Literal
from uuid import UUID

EditionName = Literal["desktop", "web"]
AuthMethod = Literal["app_token", "session", "bearer", "system"]


@dataclass(frozen=True)
class Actor:
    owner_id: UUID
    edition: EditionName
    authenticated_by: AuthMethod


_BOUND: ContextVar[Actor | None] = ContextVar("stacks_actor", default=None)


def bound() -> Actor | None:
    """The actor bound to the current request or job, if any."""
    return _BOUND.get()


def bind_for_request(actor: Actor) -> None:
    """Bind `actor` for the rest of the current task. Requests run in their
    own task, so the binding ends with the request."""
    _BOUND.set(actor)


@contextmanager
def bind(actor: Actor) -> Iterator[Actor]:
    """Bind `actor` for a block of work (a job, a test)."""
    token = _BOUND.set(actor)
    try:
        yield actor
    finally:
        _BOUND.reset(token)
