"""Metering for anything that costs money.

`check` runs before a model call and raises `BudgetExceededError` (from
`common.usage_repo`) when the call must not happen; `record` runs after it
with the provider's real token counts. A check gates and never reserves:
an in-flight call is never cut off (decision C-63).

Desktop counts only the user's own optional monthly cloud budget: local
models are free, and own-key spend is the user's own money. The web edition
meters platform credits against tier budgets and the global circuit
breaker (docs/plan-dual-edition.md, "Cost-based tiers").
"""

from __future__ import annotations

from typing import Protocol
from uuid import UUID


class CostMeter(Protocol):
    def check(
        self, *, task: str, provider: str, is_local: bool, connection: str = ""
    ) -> None:
        """Before a model call. `connection` says whose key serves it (on
        web, `platform:<preset>` or `own:<preset>`); only platform calls are
        metered against a budget."""
        ...

    def check_storage(self, *, course_id: UUID, incoming_bytes: int) -> None:
        """Before a file is stored: raises when it would exceed the account's
        cloud storage caps. The desktop stores on the user's own disk, so its
        meter never refuses."""
        ...

    def record(
        self,
        *,
        task: str,
        provider: str,
        model: str,
        input_tokens: int,
        output_tokens: int,
        course_id: UUID | None,
        is_local: bool,
        usage_reported: bool,
        cache_read_tokens: int,
        cache_write_tokens: int,
        connection: str = "",
    ) -> None: ...
