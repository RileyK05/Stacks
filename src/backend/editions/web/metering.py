"""Metering and model routing for the web edition (security rule 11).

Tiers meter only what costs the project money (docs/plan-dual-edition.md
"Cost-based tiers"):

- **Routing.** A task's model comes from the account's tier
  (`configs/tiers.toml`), never from the client. If the account saved its own
  key for that provider, the call uses it and is not counted; otherwise it
  uses the platform key and is metered.
- **Before a platform call:** the email must be verified, the tier's weekly
  budget (interactive tasks) or ingestion budget (OCR) must have room, and
  the global circuit breaker must be open. Each refusal raises
  `BudgetExceededError`, which the proxy turns into a 429 so a desktop falls
  back to its own key or local model. A check gates and never reserves
  (decision C-63): concurrent calls can overshoot slightly, and the provider
  consoles' hard limits bound that (rule 12).
- **After every call:** an append-only `cost_ledger` row (metered or not),
  and, for platform calls, the breaker's day and week counters.
- **Storage:** an upload must fit the tier's per-course and total caps.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID, uuid4

from src.backend.common.db import connection
from src.backend.common.usage_repo import BudgetExceededError
from src.backend.editions.web.config import Tier, load_tiers, platform_key
from src.backend.ports.actor import bound, system_scope

INGESTION_TASKS = frozenset({"ocr"})
PLATFORM, OWN = "platform", "own"


class StorageLimitError(RuntimeError):
    pass


class PlatformBudgetError(BudgetExceededError):
    """A refused platform call, with a message for the student. A subclass of
    the desktop's budget error, so the same handlers answer it (402 in the
    API, 429 from the proxy)."""

    def __init__(self, message: str) -> None:
        self.spent = 0
        self.budget = 0
        RuntimeError.__init__(self, message)


def _week_start(now: datetime) -> datetime:
    start = now.astimezone(UTC).replace(hour=0, minute=0, second=0, microsecond=0)
    return start - timedelta(days=start.weekday())


def _periods(now: datetime) -> tuple[str, str]:
    year, week, _ = now.astimezone(UTC).isocalendar()
    return f"day:{now.astimezone(UTC).date().isoformat()}", f"week:{year}-W{week:02d}"


def _account() -> dict[str, Any]:
    actor = bound()
    if actor is None:
        raise PlatformBudgetError("sign in to use platform models")
    with connection() as conn:
        row = conn.execute(
            "SELECT account_id, tier, email_verified_at FROM accounts"
            " WHERE account_id = :id",
            {"id": actor.owner_id},
        ).fetchone()
    if row is None:
        raise PlatformBudgetError("sign in to use platform models")
    return dict(row)


def tier_for(row: dict[str, Any]) -> Tier:
    return load_tiers().tiers[row["tier"]]


def own_key(preset: str) -> str | None:
    from src.backend.editions.web import keys

    return keys.load(preset)


def route_model(task: str, task_class: Any, choice: Any, bigger: bool) -> Any:
    """The endpoint for `task`, chosen by the account's tier. The chat's
    model picker and the "bigger model" slot don't apply on web: the tier
    decides, so a client can never ask the platform for a costlier model."""
    del task_class, choice, bigger
    from src.backend.common import providers

    row = _account()
    route = tier_for(row).model_for(task)
    preset = providers.load_models_config().presets[route.preset]
    own = own_key(route.preset)
    key = own or platform_key(route.preset)
    if key is None:
        return None
    return providers.ResolvedProvider(
        name=route.preset,
        base_url=preset.base_url,
        model=route.model,
        api_key=key,
        is_local=False,
        connection=f"{OWN if own else PLATFORM}:{route.preset}",
        label="your key" if own else "Stacks",
    )


def routed_presets() -> list[str]:
    """The presets the bound account's tier sends calls to, in order."""
    tier = tier_for(_account())
    seen: list[str] = []
    for route in (tier.default, *tier.tasks.values()):
        if route.preset not in seen:
            seen.append(route.preset)
    return seen


def _metered_tokens(conn: Any, since: datetime, *, ingestion: bool) -> int:
    clause = "task = 'ocr'" if ingestion else "(task IS NULL OR task <> 'ocr')"
    row = conn.execute(
        "SELECT COALESCE(SUM(input_tokens + output_tokens), 0) AS spent"
        " FROM cost_ledger WHERE kind = 'tokens' AND metered = 1"
        f" AND created_at >= :since AND {clause}",
        {"since": since},
    ).fetchone()
    return int(row["spent"])


class WebCostMeter:
    def check(
        self, *, task: str, provider: str, is_local: bool, connection: str = ""
    ) -> None:
        del provider, is_local
        if not connection.startswith(PLATFORM):
            return
        row = _account()
        if row["email_verified_at"] is None:
            raise PlatformBudgetError(
                "confirm your email to use Stacks credits (or add your own key)"
            )
        tier = tier_for(row)
        now = datetime.now(UTC)
        ingestion = task in INGESTION_TASKS
        with _ledger_connection() as conn:
            spent = _metered_tokens(conn, _week_start(now), ingestion=ingestion)
        budget = tier.weekly_ingestion_tokens if ingestion else tier.weekly_tokens
        if spent >= budget:
            raise PlatformBudgetError(
                "this week's Stacks credits are used up; they renew on Monday"
                " (your own key and local models still work)"
            )
        breaker = load_tiers().breaker
        day, week = _periods(now)
        with system_scope(), _ledger_connection() as conn:
            totals = {
                r["period"]: int(r["tokens"])
                for r in conn.execute(
                    "SELECT period, tokens FROM platform_spend"
                    " WHERE period IN (:d, :w)",
                    {"d": day, "w": week},
                ).fetchall()
            }
        if (
            totals.get(day, 0) >= breaker.daily_platform_tokens
            or totals.get(week, 0) >= breaker.weekly_platform_tokens
        ):
            raise PlatformBudgetError(
                "Stacks credits are paused for everyone right now; your own key"
                " and local models still work"
            )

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
    ) -> None:
        del is_local, usage_reported, cache_read_tokens, cache_write_tokens
        metered = connection.startswith(PLATFORM)
        with _ledger_connection() as conn:
            label = None
            if course_id is not None:
                found = conn.execute(
                    "SELECT name FROM courses WHERE course_id = :id", {"id": course_id}
                ).fetchone()
                label = found["name"] if found else None
            conn.execute(
                "INSERT INTO cost_ledger (ledger_id, kind, task, preset, model,"
                " input_tokens, output_tokens, metered, course_id, course_label)"
                " VALUES (:id, 'tokens', :task, :preset, :model, :inputs, :outputs,"
                " :metered, :course, :label)",
                {
                    "id": uuid4(),
                    "task": task,
                    "preset": provider,
                    "model": model,
                    "inputs": input_tokens,
                    "outputs": output_tokens,
                    "metered": int(metered),
                    "course": course_id,
                    "label": label,
                },
            )
            conn.commit()
        if metered:
            with system_scope(), _ledger_connection() as conn:
                for period in _periods(datetime.now(UTC)):
                    conn.execute(
                        "INSERT INTO platform_spend (period, tokens) VALUES (:p, :t)"
                        " ON CONFLICT (period) DO UPDATE"
                        " SET tokens = platform_spend.tokens + excluded.tokens",
                        {"p": period, "t": input_tokens + output_tokens},
                    )
                conn.commit()

    def check_storage(self, *, course_id: UUID, incoming_bytes: int) -> None:
        tier = tier_for(_account())
        with _ledger_connection() as conn:
            course = conn.execute(
                "SELECT COALESCE(SUM(size_bytes), 0) AS used FROM sources"
                " WHERE course_id = :course",
                {"course": course_id},
            ).fetchone()
            total = conn.execute(
                "SELECT COALESCE(SUM(size_bytes), 0) AS used FROM sources"
            ).fetchone()
        if int(course["used"]) + incoming_bytes > tier.max_course_storage_bytes:
            raise StorageLimitError("this course is at its cloud storage limit")
        if int(total["used"]) + incoming_bytes > tier.max_total_storage_bytes:
            raise StorageLimitError("your account is at its cloud storage limit")


def _ledger_connection() -> Any:
    return connection()


def usage_summary() -> dict[str, Any]:
    """This week's metered spend against the account's budgets, plus cloud
    storage used, for the account page."""
    row = _account()
    tier = tier_for(row)
    now = datetime.now(UTC)
    with connection() as conn:
        spent = _metered_tokens(conn, _week_start(now), ingestion=False)
        ingestion = _metered_tokens(conn, _week_start(now), ingestion=True)
        storage = conn.execute(
            "SELECT COALESCE(SUM(size_bytes), 0) AS used FROM sources"
        ).fetchone()
    return {
        "tier": row["tier"],
        "email_verified": row["email_verified_at"] is not None,
        "week_start": _week_start(now).isoformat(),
        "tokens": {"spent": spent, "budget": tier.weekly_tokens},
        "ingestion_tokens": {
            "spent": ingestion,
            "budget": tier.weekly_ingestion_tokens,
        },
        "storage_bytes": {
            "used": int(storage["used"]),
            "budget": tier.max_total_storage_bytes,
        },
    }
