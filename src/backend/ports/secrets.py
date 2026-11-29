"""Named secrets: provider API keys, Canvas credentials, tokens.

Desktop keeps them in the OS credential store. The web edition keeps
platform keys in its environment and encrypts users' own keys at rest
(security rule 13). Either way a secret never enters a log, a response
body after it is saved, or the repository.
"""

from __future__ import annotations

from typing import Protocol


class SecretStore(Protocol):
    def get(self, name: str) -> str | None:
        """The stored value, or None when nothing is stored under `name`.
        Raises when the store itself is unavailable, so a missing key and
        a locked store are never confused."""
        ...

    def set(self, name: str, value: str) -> None: ...

    def delete(self, name: str) -> None:
        """Idempotent: deleting a missing secret is not an error."""
        ...
