"""Who a request or job acts for.

Every owner-scoped read and write is filtered by `Actor.owner_id`
(security rule 5). On desktop there is one owner per database: the local
owner, created once and kept in `app_settings`. On web it is the signed-in
account. The actor always comes from the server side (the app token, a
session, a verified bearer token), never from a value the client sends.
"""

from __future__ import annotations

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
