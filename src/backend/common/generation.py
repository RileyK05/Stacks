"""One bounded operation for output recovery and nested content/schema repairs.

Counts cover requests, not just delivered answers. Estimated input reservations
are internal safeguards; only provider-reported counts belong in the usage ledger.
"""

from __future__ import annotations

import json
import math
import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field, replace
from typing import Any, Literal

from src.backend.common import model_capabilities, model_profiles, providers
from src.backend.common.generation_config import (
    GenerationPolicy,
    load_generation_policy,
)
from src.backend.common.providers import ResolvedProvider

# The largest first request for a model whose ceiling is known: room for
# thinking plus a long workspace item, while keeping the operation's
# requested-token bound meaningful.
FIRST_CALL_CAP = 32768


class GenerationLimitError(RuntimeError):
    """A request cannot fit, or its shared recovery allowance is exhausted."""


@dataclass(frozen=True)
class CallLimits:
    output_tokens: int
    output_ceiling: int
    input_tokens_estimate: int
    context_tokens: int | None
    available_output_tokens: int | None
    max_recoveries: int
    images: bool = False
    # No profile: the ceiling is the task's need, not a known model limit, so
    # one retry goes straight there instead of doubling through wasted calls.
    jump_to_ceiling: bool = False

    def wider(self) -> CallLimits | None:
        ceiling = self.output_ceiling
        if self.available_output_tokens is not None:
            if self.images:
                # Image token costs are not inferred from PNG byte counts.
                return None
            ceiling = min(ceiling, self.available_output_tokens)
        allowance = (
            ceiling if self.jump_to_ceiling else min(self.output_tokens * 2, ceiling)
        )
        return (
            replace(self, output_tokens=allowance)
            if allowance > self.output_tokens
            else None
        )


def plan_call(
    task: str,
    endpoint: ResolvedProvider,
    prompt: str,
    *,
    response_schema: dict[str, Any] | None = None,
    images: bool = False,
    policy: GenerationPolicy | None = None,
) -> CallLimits:
    policy = policy or load_generation_policy()
    demand = policy.tasks[task]
    defaults = providers.load_models_config().generation
    profile = model_profiles.profile_for(endpoint.model)
    preferred = (
        profile.max_output_tokens
        if profile and profile.max_output_tokens is not None
        else defaults.max_output_tokens
    )
    ceiling = profile.output_token_limit if profile else None
    # An unknown model starts at the short default, but a reply it cut off
    # may widen up to what the task asks for: a quiz or study guide needs
    # more than 2048 tokens and otherwise fails outright.
    ceiling = ceiling or max(
        preferred, demand.desired_output_tokens, demand.widen_to_output_tokens or 0
    )
    thinking = task_thinking(task, endpoint.model, policy)
    if thinking:
        # A reasoning model still needs room to think, but it must not claim
        # its full maximum for every task: a 1024-token summary reserving
        # 16384 against the shared budget starves the rest of the operation.
        desired = min(
            preferred, demand.desired_output_tokens * demand.reasoning_multiplier
        )
    else:
        desired = min(demand.desired_output_tokens, preferred)
    output = min(desired, ceiling)
    if profile is None or profile.max_output_tokens is None:
        # The provider states this model's ceiling (Anthropic's Models API):
        # ask for what the task needs at once instead of the unknown-model
        # default. Output is billed as generated, not as requested, and a
        # thinking model spends part of it reasoning: a 5-question quiz on
        # Claude Haiku 5.5 used ~5,000 tokens, so every 2048-token first
        # call was cut off and redone.
        known = model_capabilities.capabilities_for(endpoint).max_output_tokens
        if known:
            caps = model_capabilities.capabilities_for(endpoint)
            thinks = caps.thinks and demand.reasoning is not False
            want = demand.desired_output_tokens * (
                demand.reasoning_multiplier if thinks else 1
            )
            output = min(known, max(output, min(want, FIRST_CALL_CAP)))
            ceiling = min(known, max(output, demand.widen_to_output_tokens or 0, want))
    context = profile.context_window_tokens if profile else None
    if endpoint.name == "local":
        from src.backend.runtime.config import load_runtime_config
        from src.backend.runtime.user_models import find_model

        if find_model(endpoint.model) is not None:
            allocated = load_runtime_config().llama_cpp.context_size
            context = min(context, allocated) if context is not None else allocated
            # The managed llama-server has no smaller separate output allocation.
            ceiling = (
                min(ceiling, context)
                if profile and profile.output_token_limit
                else context
            )
    framing = json.dumps(response_schema, ensure_ascii=False) if response_schema else ""
    estimate = (
        math.ceil(
            len((prompt + framing).encode("utf-8")) / policy.input_bytes_per_token
        )
        + policy.framing_tokens
    )
    available = (
        context - estimate - policy.context_margin_tokens
        if context is not None
        else None
    )
    if available is not None:
        if available < policy.min_output_tokens:
            raise GenerationLimitError(
                "This request has too much material for the selected model. "
                "Select fewer sources, focus on one section, or choose another model."
            )
        output = min(output, available)
    return CallLimits(
        output,
        ceiling,
        estimate,
        context,
        available,
        demand.max_recoveries,
        images,
        jump_to_ceiling=endpoint.name != "local"
        and (profile is None or profile.output_token_limit is None),
    )


@dataclass
class Operation:
    policy: GenerationPolicy
    clock: Callable[[], float] = field(default_factory=lambda: time.monotonic)
    started: float = field(init=False)
    calls: int = 0
    http_requests: int = 0
    requested_tokens: int = 0
    reported_input_tokens: int = 0
    reported_output_tokens: int = 0
    missing_usage_calls: int = 0
    endpoints: dict[str, ResolvedProvider | None] = field(default_factory=dict)
    local_fallbacks: set[str] = field(default_factory=set)

    def __post_init__(self) -> None:
        self.started = self.clock()

    def remaining_seconds(self) -> float:
        remaining = self.policy.max_elapsed_seconds - (self.clock() - self.started)
        if remaining <= 0:
            raise GenerationLimitError(
                "Preparing this response took too long. Try a more focused request "
                "or choose a faster model."
            )
        return remaining

    def reserve(self, tokens: int) -> None:
        self.remaining_seconds()
        if self.requested_tokens + tokens > self.policy.max_requested_tokens:
            raise GenerationLimitError(
                "I couldn't finish this request within its generation allowance. "
                "Try one section at a time or choose another model."
            )
        self.requested_tokens += tokens

    def begin_call(self, limits: CallLimits) -> None:
        if self.calls >= self.policy.max_calls:
            raise GenerationLimitError(
                "I couldn't finish a usable response after several attempts. "
                "Try a more focused request or another model."
            )
        self.reserve(limits.input_tokens_estimate + limits.output_tokens)
        self.calls += 1

    def endpoint(
        self, key: str, resolve: Callable[[], ResolvedProvider | None]
    ) -> ResolvedProvider | None:
        if key not in self.endpoints:
            self.endpoints[key] = resolve()
        return self.endpoints[key]

    def record_usage(self, inputs: int, outputs: int, reported: bool) -> None:
        self.reported_input_tokens += inputs
        self.reported_output_tokens += outputs
        if not reported:
            self.missing_usage_calls += 1


@dataclass
class _Call:
    operation: Operation
    limits: CallLimits
    http_requests: int = 0

    def before_http(self, body: dict[str, Any]) -> float:
        op = self.operation
        remaining = op.remaining_seconds()
        if op.http_requests >= op.policy.max_http_requests:
            raise GenerationLimitError(
                "The model couldn't complete this response after several requests. "
                "Try again with a more focused request or another model."
            )
        if self.http_requests:
            output = int(
                body.get("max_tokens")
                or body.get("max_completion_tokens")
                or self.limits.output_tokens
            )
            op.reserve(self.limits.input_tokens_estimate + output)
        self.http_requests += 1
        op.http_requests += 1
        return remaining


_OPERATION: ContextVar[Operation | None] = ContextVar(
    "generation_operation", default=None
)
_CALL: ContextVar[_Call | None] = ContextVar("generation_call", default=None)


@contextmanager
def operation(
    policy: GenerationPolicy | None = None,
    *,
    clock: Callable[[], float] | None = None,
    fresh: bool = False,
) -> Iterator[Operation]:
    """Bound one unit of model work. Nested calls join the outer operation
    unless `fresh` is set: a recovery that must not be starved by the work
    that already failed (a per-page OCR fallback) starts its own budget."""
    active = _OPERATION.get()
    if active is not None and not fresh:
        yield active
        return
    active = Operation(policy or load_generation_policy(), clock or time.monotonic)
    token = _OPERATION.set(active)
    try:
        yield active
    finally:
        _OPERATION.reset(token)


def task_thinking(
    task: str, model: str, policy: GenerationPolicy | None = None
) -> bool:
    """Whether this call lets the model reason: the task's override in
    configs/generation.toml, else the model's profile, else the default."""
    demand = (policy or load_generation_policy()).tasks.get(task)
    if demand is not None and demand.reasoning is not None:
        return demand.reasoning
    profile = model_profiles.profile_for(model)
    if profile is not None:
        return profile.reasoning
    return providers.load_models_config().generation.enable_thinking


def output_allowance() -> int | None:
    active = _CALL.get()
    return active.limits.output_tokens if active is not None else None


_OUTPUT_CAP: ContextVar[int | None] = ContextVar("generation_output_cap", default=None)


@contextmanager
def output_cap(tokens: int) -> Iterator[None]:
    """Bound every request in this block to `tokens` of output, whatever the
    model's profile allows: the web edition's per-task caps on platform
    calls (security rule 11). The desktop never sets one."""
    token = _OUTPUT_CAP.set(tokens)
    try:
        yield
    finally:
        _OUTPUT_CAP.reset(token)


def max_output_tokens(planned: int) -> int:
    """`planned`, lowered to the active output cap if one is set."""
    cap = _OUTPUT_CAP.get()
    return planned if cap is None else min(planned, cap)


def before_http(body: dict[str, Any]) -> float | None:
    active = _CALL.get()
    return active.before_http(body) if active is not None else None


def record_usage(inputs: int, outputs: int, reported: bool = True) -> None:
    active = _OPERATION.get()
    if active is not None:
        active.record_usage(inputs, outputs, reported)


Recovery = Literal["empty", "length"]


def complete[T](
    limits: CallLimits,
    invoke: Callable[[], T],
    classify: Callable[[Exception], Recovery | None],
) -> T:
    """Regenerate a complete bounded unit; never splice incomplete JSON."""
    with operation() as op:
        recovered = 0
        empty_retried = False
        while True:
            op.begin_call(limits)
            token = _CALL.set(_Call(op, limits))
            try:
                result = invoke()
                return result
            except Exception as error:
                kind = classify(error)
                if recovered >= limits.max_recoveries or kind is None:
                    raise
                if kind == "empty":
                    if empty_retried:
                        raise
                    empty_retried = True
                else:
                    wider = limits.wider()
                    if wider is None:
                        raise
                    limits = wider
                recovered += 1
            finally:
                _CALL.reset(token)
