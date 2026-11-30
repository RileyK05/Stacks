"""The model seams: `generate` (chat models) and `embed` (encoders).

Every generation call in the backend goes through `generate`: task +
prompt in, text out — routed, checked, and recorded. Which endpoint serves
a task is `providers.resolve` (the user's choice per task class, then the
development `.env` fallback); swapping providers never touches ingestion
or tutor code.

Contract (enforced here, not by callers remembering):
- the endpoint is pinned for one operation; a Settings change applies to
  the next operation without a restart;
- a cloud call checks the user's optional monthly token budget BEFORE the
  request (an in-flight call is never cut off); local calls are free;
- the usage row is recorded AFTER the call with the provider's real token
  counts — usage is inspectable, never estimated;
- a cloud provider that rate-limits (HTTP 429, e.g. OpenRouter's free
  daily cap) falls back to the local model once, and the result says so.

Provider contract: any OpenAI-compatible chat-completions endpoint — the
bundled llama.cpp server, Ollama / LM Studio, OpenRouter, OpenAI, or a
custom URL. Local models get `enable_thinking: false` by default: small
models deliberate at length and llama.cpp ignores JSON-schema constraints
while thinking (plan §6.3).

Embeddings are a SEPARATE seam (`embed_*`), deliberately not `generate`:
the embedding model runs in-process, so it records nothing and sends no
course text anywhere. Its contract lives in configs/embeddings.toml. Vectors
carry model identity; dimension is enforced on write and read.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import re
import threading
import time
from collections.abc import Callable, Iterator, Sequence
from contextvars import ContextVar
from dataclasses import dataclass
from typing import Any, Protocol, cast
from uuid import UUID

import httpx
import numpy as np
from src.backend import ports
from src.backend.common import (
    chat_stream,
    generation,
    model_capabilities,
    model_profiles,
    power,
    prompt_cache,
    providers,
)
from src.backend.common.embeddings_config import EmbeddingPolicy, load_embedding_policy
from src.backend.common.generation_config import load_generation_policy
from src.backend.common.providers import ProviderChoice, ResolvedProvider

logger = logging.getLogger(__name__)
_USAGE_RECORDER: ContextVar[Callable[[int, int, bool], None] | None] = ContextVar(
    "generation_usage_recorder", default=None
)
# (cache-read, cache-write) input tokens of the call being recorded, as the
# provider reported them; part of the input count, kept apart in the ledger.
_CACHE_USAGE: ContextVar[tuple[int, int]] = ContextVar(
    "generation_cache_usage", default=(0, 0)
)

# Presets for servers the user runs (not the bundled one). They get the
# runtime-specific reasoning switches that cloud APIs would reject.
SELF_HOSTED_PRESETS = frozenset({"custom", "lmstudio", "ollama"})
# Cloud endpoints that take OpenAI's `reasoning_effort` to turn thinking off.
REASONING_EFFORT_PRESETS = frozenset({"ollama_cloud"})
# Served through the official SDK's Messages API (`_call_anthropic`).
ANTHROPIC = "anthropic"
_ANTHROPIC_FALLBACK_BETA = "server-side-fallback-2026-07-01"


class _LocalRunnerGate:
    """One bundled llama-server call at a time, with foreground priority.

    An interactive request may wait for the current call to finish, but a
    background request never starts while an interactive one is waiting.
    Nested local calls in the same thread pass through so a repair or
    fallback cannot deadlock itself."""

    def __init__(self) -> None:
        self._condition = threading.Condition()
        self._active = 0
        self._interactive_waiting = 0
        self._local = threading.local()

    @contextlib.contextmanager
    def turn(self, interactive: bool) -> Iterator[None]:
        if getattr(self._local, "held", False):
            yield
            return
        with self._condition:
            if interactive:
                self._interactive_waiting += 1
                try:
                    while self._active:
                        self._condition.wait()
                finally:
                    self._interactive_waiting -= 1
            else:
                while self._active or self._interactive_waiting:
                    self._condition.wait()
            self._active += 1
            self._local.held = True
        try:
            yield
        finally:
            self._local.held = False
            with self._condition:
                self._active -= 1
                self._condition.notify_all()


_LOCAL_RUNNER = _LocalRunnerGate()


@dataclass(frozen=True)
class GenerationResult:
    text: str
    model: str
    input_tokens: int
    output_tokens: int
    provider: str = ""
    # True when a rate-limited cloud provider fell back to the local model;
    # the UI shows this so a weaker answer is never silently substituted.
    fell_back_to_local: bool = False
    usage_reported: bool = True


class ProviderUnavailableError(RuntimeError):
    """No provider is configured, or the call failed. Callers surface this
    as a retryable stage failure / 503, never as a partial row write.

    `transient` marks failures worth retrying (a dropped connection, a
    timeout, a 5xx). It is set explicitly at each raise site, never inferred
    from the message text: rewording a provider's error must not silently
    change retry behaviour."""

    def __init__(self, message: str, *, transient: bool = False) -> None:
        super().__init__(message)
        self.transient = transient


class ProviderRateLimitedError(ProviderUnavailableError):
    """The provider answered 429 (rate limit / daily free-model cap)."""


class ProviderRequestRejectedError(ProviderUnavailableError):
    """The provider refused the request itself (4xx other than 429) —
    e.g. a model without structured-output support rejecting
    `response_format`. Retrying without that option may succeed."""


class EmptyModelError(ProviderUnavailableError):
    """The provider returned no usable text. Stages must fail on this —
    a model stage that 'succeeds' while writing no rows is a false
    success that empties the course knowledge base."""


class ModelOutputTruncatedError(ProviderUnavailableError):
    """The provider stopped at its output limit; partial text is unsafe to use."""

    def __init__(
        self,
        message: str,
        *,
        partial_text: str = "",
        output_limit: int = 0,
        input_tokens: int = 0,
        output_tokens: int = 0,
        usage_reported: bool = False,
    ) -> None:
        super().__init__(message)
        self.partial_text = partial_text
        self.output_limit = output_limit
        self.input_tokens = input_tokens
        self.output_tokens = output_tokens
        self.usage_reported = usage_reported


class ModelReasoningOnlyError(ProviderUnavailableError):
    """The model finished after thinking and returned no visible answer."""


class ModelRefusalError(ProviderUnavailableError):
    """The model refused the request (e.g. moderation) instead of answering.

    Some providers return a refusal with HTTP 200 and finish_reason "stop",
    so the text looks like a normal reply. Left unchecked, a refusal would be
    shown to the student as the answer or trigger a pointless repair cycle."""


# A moderation refusal is a short canned message about the request itself, so
# it is matched as the whole reply, allowing a short reason clause. An
# unanchored phrase search turns ordinary prose ("The 1836 request was rejected
# by the Mexican Congress.") into a refusal that loses the answer or the OCR
# page (R4-NEW-a). Common short variants are covered (R5-NEW-h).
# A reason clause is part of a canned refusal only when it is about
# moderation. "because Congress feared war" is a history answer (R6-NEW-d).
_REFUSAL_RE = re.compile(
    r"^\W{0,4}(?:i (?:am|'m) sorry[,:]?\s+|sorry[,:]?\s+)?"
    r"(?:(?:the|this|your|a|my) )?(?:request|query|prompt|message|input)"
    r"(?: (?:was|has been|is|had been|got))?"
    r" (?:rejected|blocked|declined|flagged|refused|cannot be (?:answered|processed))"
    r"(?:[.]?\s*(?:as|because|due to|for)\b[^.!?\n]{0,80}"
    r"\b(?:sensitive|policy|policies|guideline|guidelines|safety|unsafe|"
    r"high\s+risk|content|violat\w*|prohibited|inappropriate|"
    r"moderat\w*)\b[^.!?\n]{0,40})?"
    r"[.!]?\s*$"
    r"|^\W{0,4}(?:请求被拒绝|无法处理|无法回答|拒绝回答)[。！!.\s]*$",
    re.IGNORECASE,
)
_REFUSAL_MAX_CHARS = 280


def generate(
    task: str,
    prompt: str,
    *,
    course_id: UUID | None = None,
    images: Sequence[bytes] | None = None,
    response_schema: dict[str, Any] | None = None,
    bigger: bool = False,
    choice: ProviderChoice | None = None,
) -> GenerationResult:
    """Route, bound, recover and record one task through the chosen model."""
    with generation.operation() as operation:
        try:
            return _generate(
                task,
                prompt,
                course_id=course_id,
                images=images,
                response_schema=response_schema,
                bigger=bigger,
                choice=choice,
                operation=operation,
            )
        except generation.GenerationLimitError as error:
            raise ProviderUnavailableError(str(error)) from error


def _generate(
    task: str,
    prompt: str,
    *,
    course_id: UUID | None,
    images: Sequence[bytes] | None,
    response_schema: dict[str, Any] | None,
    bigger: bool,
    choice: ProviderChoice | None,
    operation: generation.Operation,
) -> GenerationResult:
    """One routed, recorded model call. `images` carries PNG page renders
    for the multimodal OCR task. `response_schema`, when given, asks the
    endpoint to constrain output to that JSON schema. `bigger` routes an
    interactive task to the user's "bigger model" slot instead; `choice`
    (a chat's model picker) names the endpoint outright. Neither an
    explicit choice nor the bigger model falls back to another model when
    rate-limited: the user picked it on purpose."""
    cls = providers.task_class(task)
    if bigger:
        if cls != providers.TaskClass.INTERACTIVE:
            raise ValueError(f"only interactive tasks can ask a bigger model: {task}")
        cls = providers.TaskClass.BIGGER
    key = cls.value + (
        choice.model_dump_json() if choice is not None and not bigger else ""
    )
    router = ports.active().route_model
    endpoint = operation.endpoint(
        key,
        lambda: (
            router(task, cls, choice, bigger)
            if router is not None
            else providers.resolve_choice(choice)
            if choice is not None and not bigger
            else providers.resolve(cls)
        ),
    )
    if endpoint is None:
        if bigger:
            message = (
                "no bigger model configured — set one under Settings → Models, "
                "or LLM_BIGGER_BASE_URL and LLM_BIGGER_MODEL in development"
            )
        elif choice is not None:
            message = (
                "this chat's model isn't available — check its connection "
                "and key in Settings, or pick another model"
            )
        else:
            message = "no model provider configured — choose one in Settings"
        raise ProviderUnavailableError(message)
    # A routed call (the web edition's tier router) never falls back to a
    # local model: a server has none, and the tier chose the model.
    pinned = bigger or choice is not None or router is not None
    interactive = providers.task_class(task) is not providers.TaskClass.BACKGROUND
    fell_back = key in operation.local_fallbacks
    try:
        ports.costs().check(
            task=task,
            provider=endpoint.name,
            is_local=endpoint.is_local,
            connection=endpoint.connection,
        )
        if endpoint.name == "local":
            with _LOCAL_RUNNER.turn(interactive):
                _ensure_local_runtime(endpoint.model)
                raw_text, input_tokens, output_tokens, usage_reported = _complete_call(
                    task,
                    endpoint,
                    prompt,
                    course_id=course_id,
                    images=images,
                    response_schema=response_schema,
                    operation=operation,
                )
        else:
            raw_text, input_tokens, output_tokens, usage_reported = _complete_call(
                task,
                endpoint,
                prompt,
                course_id=course_id,
                images=images,
                response_schema=response_schema,
                operation=operation,
            )
    except ProviderRateLimitedError as limited:
        # The user asked for the bigger model on purpose: quietly answering
        # with the small one instead would defeat the button.
        profile = model_profiles.profile_for(endpoint.model)
        if pinned or (profile is not None and not profile.allow_local_fallback):
            raise
        local = _local_fallback(endpoint)
        if local is None:
            raise
        logger.warning(
            "%s rate-limited task %s; falling back to the local model",
            endpoint.name,
            task,
        )
        try:
            with _LOCAL_RUNNER.turn(interactive):
                _ensure_local_runtime(local.model)
                raw_text, input_tokens, output_tokens, usage_reported = _complete_call(
                    task,
                    local,
                    prompt,
                    course_id=course_id,
                    images=images,
                    response_schema=response_schema,
                    operation=operation,
                )
        except ProviderUnavailableError as err:
            # The rate limit is what the student needs to hear about, not
            # that a fallback they never set up could not start.
            logger.warning("local fallback failed too: %s", err)
            raise limited from err
        endpoint, fell_back = local, True
        operation.endpoints[key] = local
        operation.local_fallbacks.add(key)
    return GenerationResult(
        text=raw_text,
        model=endpoint.model,
        input_tokens=input_tokens,
        output_tokens=output_tokens,
        provider=endpoint.name,
        fell_back_to_local=fell_back,
        usage_reported=usage_reported,
    )


def _complete_call(
    task: str,
    endpoint: ResolvedProvider,
    prompt: str,
    *,
    course_id: UUID | None,
    images: Sequence[bytes] | None,
    response_schema: dict[str, Any] | None,
    operation: generation.Operation,
) -> tuple[str, int, int, bool]:
    limits = generation.plan_call(
        task,
        endpoint,
        prompt,
        response_schema=response_schema,
        images=bool(images),
        policy=operation.policy,
    )

    def invoke() -> tuple[str, int, int, bool]:
        result = _recorded_call(
            task,
            endpoint,
            prompt,
            course_id=course_id,
            images=images,
            response_schema=response_schema,
        )
        if not result[0].strip():
            raise EmptyModelError(
                "The model returned no usable answer. Try again with a more "
                "focused request or choose another model in Settings."
            )
        return result

    def classify(error: Exception) -> generation.Recovery | None:
        if isinstance(error, EmptyModelError):
            return "empty"
        if isinstance(error, (ModelOutputTruncatedError, ModelReasoningOnlyError)):
            return "length"
        return None

    return generation.complete(limits, invoke, classify)


def _recorded_call(
    task: str,
    endpoint: ResolvedProvider,
    prompt: str,
    *,
    course_id: UUID | None,
    images: Sequence[bytes] | None,
    response_schema: dict[str, Any] | None,
) -> tuple[str, int, int, bool]:
    recorded = False
    usage_reported = True

    def record(input_tokens: int, output_tokens: int, reported: bool = True) -> None:
        nonlocal recorded, usage_reported
        cache_read, cache_write = _CACHE_USAGE.get()
        ports.costs().record(
            task=task,
            provider=endpoint.name,
            model=endpoint.model,
            input_tokens=input_tokens,
            output_tokens=output_tokens,
            course_id=course_id,
            is_local=endpoint.is_local,
            usage_reported=reported,
            cache_read_tokens=cache_read,
            cache_write_tokens=cache_write,
            connection=endpoint.connection,
        )
        recorded = True
        usage_reported = reported
        generation.record_usage(input_tokens, output_tokens, reported)

    token = _USAGE_RECORDER.set(record)
    _CACHE_USAGE.set((0, 0))
    try:
        result = _call_provider(
            task, endpoint, prompt, images=images, response_schema=response_schema
        )
        if not recorded:
            record(result[1], result[2])
        return (*result, usage_reported)
    finally:
        _USAGE_RECORDER.reset(token)


def probe(endpoint: ResolvedProvider) -> None:
    """One tiny real completion, for Settings' connection test. Listing an
    endpoint's models proves the URL and key, not that the chosen model
    answers: a mistyped name, or a free model the provider gates, only
    fails on a real request. Raises ProviderUnavailableError with the
    provider's own reason. Unrecorded: a handful of tokens, spent only
    when the user presses Test."""
    # A cut-off or empty reply still means the model answered: a reasoning
    # model may spend the whole tiny reply thinking.
    with contextlib.suppress(
        ModelOutputTruncatedError, EmptyModelError, ModelReasoningOnlyError
    ):
        _call_provider("connection_test", endpoint, "Reply with the single word: ok")


def _ensure_local_runtime(model_id: str) -> None:
    """The "local" preset is the app's own llama.cpp server: start the
    chosen catalog model on first use. A model name outside the catalog
    (a server the user runs themselves) is left alone."""
    from src.backend.runtime.server import RuntimeUnavailableError, ensure_running
    from src.backend.runtime.user_models import find_model

    if find_model(model_id) is None:
        return
    try:
        ensure_running(model_id)
    except RuntimeUnavailableError as err:
        raise ProviderUnavailableError(
            f"the local model could not start: {err}. "
            "Download it or pick another model in Settings."
        ) from err


def _local_fallback(failed: ResolvedProvider) -> ResolvedProvider | None:
    if failed.is_local:
        return None
    preset = providers.load_models_config().presets.get("local")
    if preset is None or not preset.base_url or not preset.default_model:
        return None
    return ResolvedProvider(
        name="local",
        base_url=preset.base_url,
        model=preset.default_model,
        api_key=None,
        is_local=True,
        connection=providers.LOCAL,
        label=preset.label,
    )


def request_body(
    task: str,
    endpoint: ResolvedProvider,
    prompt: str,
    *,
    images: Sequence[bytes] | None = None,
    response_schema: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """The chat-completions request for one call: the model's profile
    (configs/models/) decides reasoning, output length and temperature;
    `[generation]` covers models without one."""
    import base64

    defaults = providers.load_models_config().generation
    if images:
        content: list[dict[str, object]] = [
            {
                "type": "image_url",
                "image_url": {
                    "url": f"data:image/png;base64,{base64.b64encode(img).decode()}"
                },
            }
            for img in images
        ]
        content.append({"type": "text", "text": prompt})
        messages: list[dict[str, object]] = [{"role": "user", "content": content}]
    else:
        messages = [{"role": "user", "content": prompt}]

    profile = model_profiles.profile_for(endpoint.model)
    thinking = generation.task_thinking(task, endpoint.model)
    body: dict[str, Any] = {
        "model": endpoint.model,
        "messages": messages,
        "temperature": (
            profile.temperature
            if profile and profile.temperature is not None
            else defaults.temperature
        ),
        "max_tokens": generation.max_output_tokens(
            generation.output_allowance()
            or (profile.max_output_tokens if profile else None)
            or defaults.max_output_tokens
        ),
    }
    if endpoint.is_local or endpoint.name in SELF_HOSTED_PRESETS:
        # Local runtimes disagree on the switch: llama-server reads the
        # template kwarg, LM Studio only honours reasoning_effort (measured:
        # MiniCPM5-2B spent ~90% of its tokens thinking with the kwarg alone).
        # Cloud APIs reject unknown fields, so neither goes to them.
        body["chat_template_kwargs"] = {"enable_thinking": thinking}
        body["reasoning_effort"] = "high" if thinking else "none"
    elif endpoint.name in REASONING_EFFORT_PRESETS and not thinking:
        # Ollama Cloud honours reasoning_effort (measured); a provider that
        # rejects it is caught by the no_runtime_switches adaptation.
        body["reasoning_effort"] = "none"
    if response_schema is not None:
        body["response_format"] = {
            "type": "json_schema",
            "json_schema": {"name": task, "schema": response_schema, "strict": True},
        }
    return body


async def _request_for_chat(
    url: str,
    body: dict[str, Any],
    headers: dict[str, str],
    timeout: float,
    stream: chat_stream.ChatStream,
) -> httpx.Response:
    try:
        async with (
            asyncio.timeout(timeout),
            httpx.AsyncClient(
                follow_redirects=True,
                timeout=httpx.Timeout(timeout, connect=min(15.0, timeout)),
            ) as client,
            client.stream("POST", url, headers=headers, json=body) as response,
        ):
            if (
                not response.is_success
                or "text/event-stream" not in response.headers.get("content-type", "")
            ):
                await response.aread()
                return response
            parts: list[str] = []
            reasoning = False
            finish = None
            usage: dict[str, Any] = {}
            async for line in response.aiter_lines():
                if not line.startswith("data:"):
                    continue
                data = line[5:].strip()
                if data == "[DONE]":
                    break
                if not data:
                    continue
                event = json.loads(data)
                if not isinstance(event, dict):
                    raise ValueError("completion stream event is not an object")
                if isinstance(event.get("usage"), dict):
                    usage = event["usage"]
                if event.get("error"):
                    return httpx.Response(response.status_code, json=event)
                choices = event.get("choices") or []
                if not choices:
                    continue
                choice = choices[0]
                if not isinstance(choice, dict):
                    raise ValueError("completion stream choice is not an object")
                finish = choice.get("finish_reason") or finish
                delta = choice.get("delta") or {}
                reasoning |= bool(
                    delta.get("reasoning_content") or delta.get("reasoning")
                )
                content = delta.get("content")
                if isinstance(content, str):
                    parts.append(content)
                    if "\n" in content:
                        stream.preview(
                            _visible_message_text("".join(parts), strip=False)
                        )
            if finish is None:
                raise ValueError("completion stream ended before a final choice")
            return httpx.Response(
                response.status_code,
                json={
                    "choices": [
                        {
                            "message": {
                                "content": "".join(parts),
                                "reasoning": reasoning,
                            },
                            "finish_reason": finish,
                        }
                    ],
                    "usage": usage,
                },
            )
    except TimeoutError as err:
        raise httpx.ReadTimeout("chat request deadline expired") from err


def _call_provider(
    task: str,
    endpoint: ResolvedProvider,
    prompt: str,
    *,
    images: Sequence[bytes] | None = None,
    response_schema: dict[str, Any] | None = None,
) -> tuple[str, int, int]:
    """The HTTP call. Returns (text, input_tokens, output_tokens) — token
    counts come from the provider's usage response, never estimated.
    Fails closed: any HTTP/parse failure raises ProviderUnavailableError
    (ProviderRateLimitedError for 429)."""
    if endpoint.name == ANTHROPIC:
        return _call_anthropic(
            task, endpoint, prompt, images=images, response_schema=response_schema
        )
    import httpx

    defaults = providers.load_models_config().generation
    body = request_body(
        task, endpoint, prompt, images=images, response_schema=response_schema
    )
    headers = (
        {"Authorization": f"Bearer {endpoint.api_key}"} if endpoint.api_key else {}
    )
    who = endpoint.label or endpoint.name
    learned = _ADAPTATIONS.setdefault((endpoint.base_url, endpoint.model), set())
    stream = chat_stream.active()
    if stream is not None:
        stream.check()
        stream.reset_preview()
        if stream.material_count and task == "tutor_answer" and response_schema is None:
            body["stream"] = True
            body["stream_options"] = {"include_usage": True}
    url = endpoint.base_url.rstrip("/") + "/chat/completions"
    try:
        # Bounded: each round re-bills the request, and a 400 vocabulary is
        # small (CR-19).
        for _ in range(_MAX_ADAPTATIONS):
            _apply_adaptations(body, learned)
            remaining = generation.before_http(body)
            timeout = defaults.request_timeout_seconds
            if remaining is not None:
                timeout = min(timeout, remaining)
            ports.costs().check(
                task=task,
                provider=endpoint.name,
                is_local=endpoint.is_local,
                connection=endpoint.connection,
            )
            if stream is not None:
                response = stream.request(
                    _request_for_chat(url, body, headers, timeout, stream)
                )
            else:
                response = httpx.post(
                    url,
                    headers=headers,
                    json=body,
                    follow_redirects=True,
                    timeout=httpx.Timeout(timeout, connect=min(15.0, timeout)),
                )
            if 200 <= response.status_code < 300:
                break
            detail = provider_error_detail(response)
            logger.warning(
                "%s answered %s (task=%s, model=%s): %s",
                endpoint.name,
                response.status_code,
                task,
                endpoint.model,
                detail,
            )
            fix = _adaptation_for(response.status_code, detail, body)
            if fix is None or fix in learned:
                break
            # Learn only explicitly rejected request parameters. Output recovery
            # belongs to the controller, which owns the shared operation budget.
            learned.add(fix)
        if response.status_code == 429:
            raise ProviderRateLimitedError(
                f"{who} is rate-limiting requests right now"
                + (f": {detail}" if detail else "")
                + ". Wait a minute or pick another model."
            )
        if 400 <= response.status_code < 500:
            raise ProviderRequestRejectedError(
                rejection_message(who, response.status_code, detail)
            )
        if response.status_code >= 500:
            raise ProviderUnavailableError(
                f"{who} had a server error ({response.status_code})"
                + (f": {detail}" if detail else "")
                + ". Try again shortly.",
                transient=True,
            )
        if 300 <= response.status_code < 400:
            raise ProviderRequestRejectedError(
                f"{who} redirected the model request. Set the connection URL to "
                "the final API endpoint and try again."
            )
        recorder = _USAGE_RECORDER.get()
        try:
            payload = response.json()
        except ValueError as err:
            if recorder is not None:
                recorder(0, 0, False)
            raise ProviderUnavailableError(
                f"{who} sent a reply Stacks could not read ({endpoint.model}): {err}",
                transient=True,
            ) from err
        usage = payload.get("usage") if isinstance(payload, dict) else None
        usage = usage if isinstance(usage, dict) else {}
        input_tokens, input_reported = _usage_count(usage.get("prompt_tokens"))
        output_tokens, output_reported = _usage_count(usage.get("completion_tokens"))
        reported = input_reported and output_reported
        details = usage.get("prompt_tokens_details")
        cached, _ = _usage_count(
            details.get("cached_tokens") if isinstance(details, dict) else None
        )
        # OpenAI-compatible servers cache prefixes on their own and report
        # the hits here (OpenAI, Ollama, DeepSeek, OpenRouter...).
        _CACHE_USAGE.set((cached, 0))
        if recorder is not None:
            recorder(input_tokens, output_tokens, reported)
        if not isinstance(payload, dict):
            raise TypeError("reply is not an object")
        if payload.get("error") and not payload.get("choices"):
            # Upstream failures can arrive inside a 200, with billed usage.
            raise ProviderUnavailableError(
                f"{who} could not answer: {provider_error_detail(response)}. "
                "Try again or pick another model.",
                transient=True,
            )
        choices = payload.get("choices")
        if (
            not isinstance(choices, list)
            or not choices
            or not isinstance(choices[0], dict)
        ):
            raise TypeError("reply has no completion choice")
        choice = choices[0]
        message = choice.get("message")
        if not isinstance(message, dict):
            raise TypeError("completion message is not an object")
        text = _visible_message_text(message.get("content"))
        if choice.get("finish_reason") == "content_filter" or (
            len(text) <= _REFUSAL_MAX_CHARS and _REFUSAL_RE.match(text)
        ):
            raise ModelRefusalError(
                f"{who} ({endpoint.model}) refused to answer this request. "
                "Try rephrasing or pick another model."
            )
        if choice.get("finish_reason") in {"length", "max_tokens"}:
            raise ModelOutputTruncatedError(
                f"{who} ({endpoint.model}) hit its output limit before finishing. "
                "Try one section at a time or pick another model.",
                partial_text=text,
                output_limit=int(
                    body.get("max_tokens") or body.get("max_completion_tokens") or 0
                ),
                input_tokens=input_tokens,
                output_tokens=output_tokens,
                usage_reported=reported,
            )
        if choice.get("finish_reason") == "stop" and not text:
            details = usage.get("completion_tokens_details")
            details = details if isinstance(details, dict) else {}
            if (
                message.get("reasoning_content")
                or message.get("reasoning")
                or details.get("reasoning_tokens")
                or (
                    isinstance(message.get("content"), str)
                    and "<think" in message["content"].lower()
                )
            ):
                raise ModelReasoningOnlyError(
                    f"{who} ({endpoint.model}) returned only reasoning and no answer. "
                    "Try the question again or pick another model."
                )
            raise EmptyModelError(
                f"{who} ({endpoint.model}) returned no usable answer. "
                "Try again or pick another model."
            )
    except chat_stream.ChatCancelledError:
        if (recorder := _USAGE_RECORDER.get()) is not None:
            recorder(0, 0, False)
        raise
    except ProviderUnavailableError:
        raise
    except httpx.ConnectError as err:
        raise ProviderUnavailableError(
            f"Could not reach {who} at {endpoint.base_url}. Check your internet "
            "connection, or that the server is running.",
            transient=True,
        ) from err
    except httpx.TimeoutException as err:
        raise ProviderUnavailableError(
            f"{who} did not answer in time ({endpoint.model}). Try again or pick "
            "a faster model.",
            transient=True,
        ) from err
    except httpx.HTTPError as err:
        logger.warning(
            "unreadable reply from %s (task=%s, model=%s): %r",
            endpoint.name,
            task,
            endpoint.model,
            err,
        )
        raise ProviderUnavailableError(
            f"{who} sent a reply Stacks could not read ({endpoint.model}): {err}",
            transient=True,
        ) from err
    except (KeyError, IndexError, TypeError, ValueError) as err:
        # A reply of the wrong shape is the model's deterministic output, not
        # a dropped connection: retrying it re-bills the same failure (R4-NEW-f).
        logger.warning(
            "malformed reply from %s (task=%s, model=%s): %r",
            endpoint.name,
            task,
            endpoint.model,
            err,
        )
        raise ProviderUnavailableError(
            f"{who} sent a reply Stacks could not read ({endpoint.model}): {err}",
            transient=False,
        ) from err
    return text, input_tokens, output_tokens


def anthropic_client(base_url: str, api_key: str | None, *, timeout: float) -> Any:
    """An SDK client pinned to the connection's URL. Passing `base_url`
    explicitly matters: the SDK otherwise honours an ambient
    ANTHROPIC_BASE_URL and would send course text somewhere else. Older
    connections saved the OpenAI-compatible `/v1` URL; the SDK adds that
    itself. Retries are the generation controller's job, not the SDK's."""
    import anthropic

    root = base_url.rstrip("/")
    if root.endswith("/v1"):
        root = root[: -len("/v1")]
    return anthropic.Anthropic(
        api_key=api_key or "", base_url=root, timeout=timeout, max_retries=0
    )


def anthropic_request(
    task: str,
    endpoint: ResolvedProvider,
    prompt: str,
    *,
    images: Sequence[bytes] | None = None,
    response_schema: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """The Messages API request for one call. No `temperature`: current
    Claude models reject sampling parameters. Effort is pinned from the
    model's profile because the API default differs between models."""
    import base64

    import anthropic

    defaults = providers.load_models_config().generation
    profile = model_profiles.profile_for(endpoint.model)
    content: list[dict[str, Any]] = [
        {
            "type": "image",
            "source": {
                "type": "base64",
                "media_type": "image/png",
                "data": base64.standard_b64encode(img).decode("ascii"),
            },
        }
        for img in images or ()
    ]
    prefix, tail = prompt_cache.split(prompt)
    block: dict[str, Any] = {"type": "text", "text": prefix}
    if prompt_cache.should_cache(endpoint.model, task, prefix):
        # This prefix (instruction + course material) was sent again within
        # the cache's lifetime: a repair or a re-ask. Mark its end so later
        # attempts read it at a tenth of the input price.
        block["cache_control"] = {"type": "ephemeral"}
    content.append(block)
    if tail.strip():
        content.append({"type": "text", "text": tail})
    output_config: dict[str, Any] = {}
    if profile and profile.effort:
        output_config["effort"] = profile.effort
    demand = load_generation_policy().tasks.get(task)
    thinking: dict[str, Any] | None = None
    if (
        demand is not None
        and demand.reasoning is False
        and output_config.get("effort") not in ("xhigh", "max")
        and model_capabilities.capabilities_for(endpoint).can_disable_thinking
    ):
        # Tasks that gain nothing from deliberation (transcription, the chat
        # summary) switch it off where the model allows: Claude models that
        # think by default spent the whole 1024-token summary allowance
        # thinking and never wrote the summary.
        thinking = {"type": "disabled"}
    if response_schema is not None:
        output_config["format"] = {
            "type": "json_schema",
            "schema": anthropic.transform_schema(response_schema),
        }
    request: dict[str, Any] = {
        "model": endpoint.model,
        "max_tokens": generation.max_output_tokens(
            generation.output_allowance()
            or (profile.max_output_tokens if profile else None)
            or defaults.max_output_tokens
        ),
        "messages": [{"role": "user", "content": content}],
    }
    if output_config:
        request["output_config"] = output_config
    if thinking is not None:
        request["thinking"] = thinking
    if profile and profile.refusal_fallback:
        request["betas"] = [_ANTHROPIC_FALLBACK_BETA]
        request["fallbacks"] = "default"
    return request


def _call_anthropic(
    task: str,
    endpoint: ResolvedProvider,
    prompt: str,
    *,
    images: Sequence[bytes] | None = None,
    response_schema: dict[str, Any] | None = None,
) -> tuple[str, int, int]:
    """One streamed Messages API call, with the same contract and error
    types as the OpenAI-compatible path. Billed input counts uncached,
    cache-write and cache-read tokens."""
    import anthropic

    who = endpoint.label or endpoint.name
    request = anthropic_request(
        task, endpoint, prompt, images=images, response_schema=response_schema
    )
    timeout = providers.load_models_config().generation.request_timeout_seconds
    remaining = generation.before_http(request)
    if remaining is not None:
        timeout = min(timeout, remaining)
    ports.costs().check(
        task=task,
        provider=endpoint.name,
        is_local=endpoint.is_local,
        connection=endpoint.connection,
    )
    client = anthropic_client(endpoint.base_url, endpoint.api_key, timeout=timeout)
    try:
        with client.beta.messages.stream(**request) as stream:
            message = stream.get_final_message()
    except anthropic.RateLimitError as err:
        raise ProviderRateLimitedError(
            f"{who} is rate-limiting requests right now: {err.message}. "
            "Wait a minute or pick another model."
        ) from err
    except anthropic.APITimeoutError as err:
        raise ProviderUnavailableError(
            f"{who} did not answer in time ({endpoint.model}). Try again or pick "
            "a faster model.",
            transient=True,
        ) from err
    except anthropic.APIConnectionError as err:
        raise ProviderUnavailableError(
            f"Could not reach {who} at {endpoint.base_url}. Check your internet "
            "connection.",
            transient=True,
        ) from err
    except anthropic.APIStatusError as err:
        detail = " ".join(str(err.message).split())[:_DETAIL_LIMIT]
        logger.warning(
            "%s answered %s (task=%s, model=%s): %s",
            endpoint.name,
            err.status_code,
            task,
            endpoint.model,
            detail,
        )
        if err.status_code >= 500 or err.status_code == 529:
            raise ProviderUnavailableError(
                f"{who} had a server error ({err.status_code}): {detail}. "
                "Try again shortly.",
                transient=True,
            ) from err
        raise ProviderRequestRejectedError(
            rejection_message(who, err.status_code, detail)
        ) from err

    usage = message.usage
    input_tokens = (
        (usage.input_tokens or 0)
        + (getattr(usage, "cache_creation_input_tokens", None) or 0)
        + (getattr(usage, "cache_read_input_tokens", None) or 0)
    )
    output_tokens = usage.output_tokens or 0
    _CACHE_USAGE.set(
        (
            getattr(usage, "cache_read_input_tokens", None) or 0,
            getattr(usage, "cache_creation_input_tokens", None) or 0,
        )
    )
    recorder = _USAGE_RECORDER.get()
    if recorder is not None:
        recorder(input_tokens, output_tokens, True)
    text = "\n".join(
        block.text for block in message.content if block.type == "text"
    ).strip()
    if message.stop_reason == "refusal":
        raise ModelRefusalError(
            f"{who} ({endpoint.model}) declined this request. "
            "Try rephrasing or pick another model."
        )
    if message.stop_reason == "max_tokens":
        raise ModelOutputTruncatedError(
            f"{who} ({endpoint.model}) hit its output limit before finishing. "
            "Try one section at a time or pick another model.",
            partial_text=text,
            output_limit=int(request["max_tokens"]),
            input_tokens=input_tokens,
            output_tokens=output_tokens,
            usage_reported=True,
        )
    if not text:
        if any(block.type == "thinking" for block in message.content):
            raise ModelReasoningOnlyError(
                f"{who} ({endpoint.model}) returned only reasoning and no answer. "
                "Try the question again or pick another model."
            )
        raise EmptyModelError(
            f"{who} ({endpoint.model}) returned no usable answer. "
            "Try again or pick another model."
        )
    return text, input_tokens, output_tokens


def _usage_count(value: Any) -> tuple[int, bool]:
    """Optional malformed usage must not discard an otherwise usable answer."""
    if isinstance(value, str) and value.isascii() and value.isdecimal():
        try:
            value = int(value)
        except ValueError:
            return 0, False
    if isinstance(value, int) and not isinstance(value, bool) and 0 <= value < 2**63:
        return value, True
    return 0, False


# Request adjustments learned per (base_url, model) from the endpoint's own
# 400 replies. Process-local: a restart simply relearns them in one call.
_ADAPTATIONS: dict[tuple[str, str], set[str]] = {}
_MAX_ADAPTATIONS = 4
_DETAIL_LIMIT = 300


def _apply_adaptations(body: dict[str, Any], learned: set[str]) -> None:
    if "max_completion_tokens" in learned and "max_tokens" in body:
        body["max_completion_tokens"] = body.pop("max_tokens")
    if "no_temperature" in learned:
        body.pop("temperature", None)
    if "no_runtime_switches" in learned:
        body.pop("chat_template_kwargs", None)
        body.pop("reasoning_effort", None)
    if "no_stream" in learned:
        body.pop("stream", None)
    if "no_stream" in learned or "no_stream_options" in learned:
        body.pop("stream_options", None)


def _adaptation_for(status: int, detail: str, body: dict[str, Any]) -> str | None:
    """Which adjustment a 400 asks for, when it names a parameter we can
    drop or rename without changing what is asked."""
    if status != 400:
        return None
    lowered = detail.lower()
    if "stream_options" in lowered and "stream_options" in body:
        return "no_stream_options"
    if "stream" in body and re.search(r"\bstream(?:ing)?\b", lowered):
        return "no_stream"
    if "max_completion_tokens" in lowered and "max_tokens" in body:
        return "max_completion_tokens"
    if "temperature" in lowered and "temperature" in body:
        return "no_temperature"
    if ("chat_template_kwargs" in lowered or "reasoning_effort" in lowered) and (
        "chat_template_kwargs" in body or "reasoning_effort" in body
    ):
        return "no_runtime_switches"
    return None


def provider_error_detail(response: Any) -> str:
    """The provider's own explanation from an error response, trimmed to one
    readable line. OpenAI-compatible APIs put it at error.message; OpenRouter
    nests the upstream provider's text under error.metadata.raw."""
    try:
        body: Any = response.json()
    except ValueError:
        body = None
    text: Any = None
    if isinstance(body, dict):
        error = body.get("error")
        if isinstance(error, dict):
            text = error.get("message")
            metadata = error.get("metadata")
            raw = metadata.get("raw") if isinstance(metadata, dict) else None
            if (
                isinstance(raw, str)
                and raw.strip()
                and (not text or "provider returned error" in str(text).lower())
            ):
                text = raw
        elif isinstance(error, str):
            text = error
        text = text or body.get("message") or body.get("detail")
    if not isinstance(text, str) or not text.strip():
        text = getattr(response, "text", "") or ""
    line = " ".join(str(text).split())
    return line if len(line) <= _DETAIL_LIMIT else line[: _DETAIL_LIMIT - 1] + "…"


def rejection_message(who: str, status: int, detail: str) -> str:
    """What the student reads when an endpoint refuses a request: the
    provider's own words plus the one setting most likely to fix it."""
    said = f': "{detail}"' if detail else ""
    lowered = detail.lower()
    if status == 401:
        hint = "The API key was not accepted; replace it in Settings."
    elif status == 402:
        hint = "The account has run out of credits."
    elif status == 404 or "model" in lowered:
        hint = (
            "Check the model name in Settings; Test on the connection lists "
            "the names it accepts."
        )
    elif status == 403:
        hint = "This key cannot use this model; pick a different model."
    else:
        hint = ""
    return f"{who} rejected the request ({status}){said}." + (
        f" {hint}" if hint else ""
    )


_THINK_BLOCK = re.compile(
    r"<think(?:\s[^>]*)?>.*?</think\s*>", re.IGNORECASE | re.DOTALL
)


def _visible_message_text(content: Any, *, strip: bool = True) -> str:
    """Read final text from OpenAI-compatible string or content-block replies.

    Some local chat templates put their private chain of thought inside
    ``<think>`` tags in the visible content. Never pass those tokens to
    downstream parsing or the UI. A reasoning model may send ``content:
    null`` when it spent the budget thinking.
    """
    if content is None:
        return ""
    if isinstance(content, list):
        pieces = [
            block["text"]
            for block in content
            if isinstance(block, dict)
            and block.get("type") in {"text", "output_text"}
            and isinstance(block.get("text"), str)
        ]
        content = "\n".join(pieces)
    if not isinstance(content, str):
        raise TypeError("message content is not text")
    visible = _THINK_BLOCK.sub("", content)
    if re.search(r"<think(?:\s[^>]*)?>", visible, re.IGNORECASE):
        return ""
    return visible.strip() if strip else visible


# ---------------------------------------------------------------------
# Embedding seam (self-hosted, in-process). See module docstring for why
# this is not `generate`.
# ---------------------------------------------------------------------


class EmbeddingDimensionError(RuntimeError):
    """The loaded model's output dimension disagrees with the config.
    A hard error on both write and read paths: the retrieval seam's
    cardinality guard would otherwise rank garbage silently."""


class _EmbeddingModel(Protocol):
    def get_embedding_dimension(self) -> int: ...

    def encode(
        self,
        texts: list[str],
        batch_size: int = ...,
        normalize_embeddings: bool = ...,
        show_progress_bar: bool = ...,
    ) -> Any: ...


@dataclass(frozen=True)
class _EmbedBackend:
    """The loaded embedding model plus its contract. Built once per process
    (model load is ~seconds; embedding is per-chunk)."""

    model: _EmbeddingModel
    policy: EmbeddingPolicy


_EMBEDDING_BACKEND: _EmbedBackend | None = None
# The small boundary-screen encoder (indexing only). Kept separate from the
# search embedder: it has its own model, dimension and pooling, and is
# never used for the vectors stored beside a chunk.
_BOUNDARY_BACKEND: _EmbedBackend | None = None
_MODEL_LOAD_LOCK = threading.RLock()
# Encoder calls in flight, and when the last one finished. The idle
# release (release_idle_encoders) frees the models only when neither
# encoder is in use, so a long indexing pass is never unloaded under it.
_ENCODERS_IN_USE = 0
_ENCODERS_LAST_USED = 0.0


@contextlib.contextmanager
def _encoder_in_use() -> Iterator[None]:
    global _ENCODERS_IN_USE, _ENCODERS_LAST_USED
    with _MODEL_LOAD_LOCK:
        _ENCODERS_IN_USE += 1
    try:
        with power.user_waiting():
            yield
    finally:
        with _MODEL_LOAD_LOCK:
            _ENCODERS_IN_USE -= 1
            _ENCODERS_LAST_USED = time.monotonic()


def release_idle_encoders(idle_seconds: float) -> bool:
    """Free the embedding model and the reranker once neither has been used
    for `idle_seconds`. Together they hold 0.7 GB or more (ONNX Runtime
    keeps its peak working buffers in an arena until the session is
    dropped), and the next search or upload loads them again in a few
    seconds. Returns whether anything was freed."""
    global _EMBEDDING_BACKEND, _RERANKER, _RERANKER_NAME, _BOUNDARY_BACKEND
    with _MODEL_LOAD_LOCK:
        loaded = (
            _EMBEDDING_BACKEND is not None
            or _RERANKER is not None
            or _BOUNDARY_BACKEND is not None
        )
        idle = time.monotonic() - _ENCODERS_LAST_USED
        if not loaded or _ENCODERS_IN_USE or idle < idle_seconds:
            return False
        _EMBEDDING_BACKEND = None
        _BOUNDARY_BACKEND = None
        _RERANKER, _RERANKER_NAME = None, None
    logger.info("released the search encoders after %.0f idle seconds", idle)
    return True


async def release_encoders_forever(stop: asyncio.Event) -> None:
    """App-lifetime task: check once a minute whether the encoders have
    sat idle long enough to free. In-memory only, so a tick costs nothing."""
    idle_seconds = load_embedding_policy().release_after_idle_seconds
    while not stop.is_set():
        try:
            await asyncio.wait_for(stop.wait(), timeout=60)
        except TimeoutError:
            release_idle_encoders(idle_seconds)


def _load_embedding_backend() -> _EmbedBackend:
    with _MODEL_LOAD_LOCK:
        return _load_embedding_backend_locked()


def _load_embedding_backend_locked(*, installed_only: bool = False) -> _EmbedBackend:
    """Idempotent model load, deferred so code paths that never embed never
    pay for it. The model runs on ONNX Runtime (common/encoders.py):
    identical output to the sentence-transformers model it replaced
    (scripts/check_encoders.py), without shipping torch."""
    global _EMBEDDING_BACKEND, _ENCODERS_LAST_USED
    if _EMBEDDING_BACKEND is not None:
        return _EMBEDDING_BACKEND
    # A preload counts as use: the idle clock starts when the model arrives.
    _ENCODERS_LAST_USED = time.monotonic()
    from src.backend.common.encoders import EMBEDDING_SPECS, OnnxEmbedder, ensure_files

    policy = load_embedding_policy()
    spec = EMBEDDING_SPECS.get(policy.model)
    if spec is None:
        raise ProviderUnavailableError(
            f"no ONNX build registered for embedding model {policy.model}"
        )
    try:
        if installed_only:
            model = OnnxEmbedder(spec, root=ensure_files(spec, allow_download=False))
        else:
            model = OnnxEmbedder(spec)
    except Exception as err:
        raise ProviderUnavailableError(f"embedding model unavailable: {err}") from err
    test_dimension = model.get_embedding_dimension()
    if test_dimension != policy.dimension:
        raise EmbeddingDimensionError(
            f"configured dimension {policy.dimension} != model's actual "
            f"{test_dimension} for {policy.model}"
        )
    _EMBEDDING_BACKEND = _EmbedBackend(model=model, policy=policy)
    _ENCODERS_LAST_USED = time.monotonic()
    return _EMBEDDING_BACKEND


def _load_boundary_backend_locked() -> _EmbedBackend:
    """The indexing-only screen encoder, loaded on first use. A missing or
    failed model is not fatal: segmentation falls back to the full
    comparison."""
    global _BOUNDARY_BACKEND, _ENCODERS_LAST_USED
    if _BOUNDARY_BACKEND is not None:
        return _BOUNDARY_BACKEND
    _ENCODERS_LAST_USED = time.monotonic()
    from src.backend.common.encoders import BOUNDARY_SPECS, OnnxEmbedder

    policy = load_embedding_policy()
    spec = BOUNDARY_SPECS.get(policy.boundary_model)
    if spec is None:
        raise ProviderUnavailableError(
            f"no ONNX build registered for boundary model {policy.boundary_model}"
        )
    try:
        model = OnnxEmbedder(spec, max_length=512, pooling="mean")
    except Exception as err:
        raise ProviderUnavailableError(
            f"boundary embedding model unavailable: {err}"
        ) from err
    dimension = model.get_embedding_dimension()
    if dimension != policy.boundary_dimension:
        raise EmbeddingDimensionError(
            f"configured boundary dimension {policy.boundary_dimension} != "
            f"model's actual {dimension} for {policy.boundary_model}"
        )
    _BOUNDARY_BACKEND = _EmbedBackend(model=model, policy=policy)
    _ENCODERS_LAST_USED = time.monotonic()
    return _BOUNDARY_BACKEND


def embed_boundary_texts(texts: Sequence[str]) -> np.ndarray:
    """Vectors for the indexing boundary screen, normalized. Raises
    ProviderUnavailableError when the optional model cannot load, so the
    caller can keep using the full model instead."""
    if not texts:
        return np.empty((0, 0), dtype=np.float32)
    with _encoder_in_use():
        with _MODEL_LOAD_LOCK:
            backend = _load_boundary_backend_locked()
        values = backend.model.encode(
            list(texts),
            batch_size=backend.policy.boundary_batch_size,
            normalize_embeddings=True,
            show_progress_bar=False,
        )
    vectors = np.asarray(values, dtype=np.float32)
    if vectors.shape != (len(texts), backend.policy.boundary_dimension):
        raise EmbeddingDimensionError(
            f"boundary model returned shape {vectors.shape}, expected "
            f"({len(texts)}, {backend.policy.boundary_dimension})"
        )
    return vectors


def prepare_search_encoder() -> None:
    """Load an installed encoder while the student opens a searchable chat."""
    if _EMBEDDING_BACKEND is not None or not _MODEL_LOAD_LOCK.acquire(blocking=False):
        return
    try:
        _load_embedding_backend_locked(installed_only=True)
    except (ProviderUnavailableError, EmbeddingDimensionError):
        logger.debug("search encoder preloading was skipped", exc_info=True)
    finally:
        _MODEL_LOAD_LOCK.release()


def loaded_placements() -> dict[str, Any]:
    """{"search": placement, "rerank": placement} of the encoders loaded now;
    None for one that is not loaded (never loaded, or freed after idle)."""
    with _MODEL_LOAD_LOCK:
        embedder = _EMBEDDING_BACKEND.model if _EMBEDDING_BACKEND else None
        boundary = _BOUNDARY_BACKEND.model if _BOUNDARY_BACKEND else None
        reranker = _RERANKER
    from src.backend.common.accelerators import CPU_PLACEMENT

    return {
        role: (getattr(model, "placement", CPU_PLACEMENT) if model else None)
        for role, model in (
            ("search", embedder),
            ("boundary", boundary),
            ("rerank", reranker),
        )
    }


def reset_embedding_backend() -> None:
    """Test/process hook: drop the cached model so a config change (or a
    fake in tests) takes effect on the next embed call."""
    global _EMBEDDING_BACKEND, _BOUNDARY_BACKEND
    with _MODEL_LOAD_LOCK:
        _EMBEDDING_BACKEND = None
        _BOUNDARY_BACKEND = None


def embedding_token_count(text: str) -> int:
    """Count document tokens without the encoder's truncation or padding."""
    with _encoder_in_use():
        backend = _load_embedding_backend()
        counter = getattr(backend.model, "token_count", None)
        value = backend.policy.document_prefix + text
        if counter is None:
            # Custom backends without a tokenizer use a conservative byte budget.
            return len(value.encode("utf-8")) + 2
        return int(counter(value))


def embed_texts(
    texts: Sequence[str],
    *,
    kind: str,
) -> list[list[float]]:
    """Embed a batch of texts under the configured model's contract."""
    return cast(list[list[float]], _embed_array(texts, kind=kind).tolist())


def _embed_array(texts: Sequence[str], *, kind: str) -> np.ndarray:
    if not texts:
        return np.empty((0, 0), dtype=np.float32)
    if kind not in ("query", "document"):
        raise ValueError(f"unknown embed kind: {kind}")
    with _encoder_in_use():
        backend = _load_embedding_backend()
        policy = backend.policy
        prefix = policy.query_prefix if kind == "query" else policy.document_prefix
        if prefix:
            texts = [f"{prefix}{text}" for text in texts]
        vectors = backend.model.encode(
            list(texts),
            batch_size=policy.batch_size,
            normalize_embeddings=True,
            show_progress_bar=False,
        )
    values = np.asarray(vectors, dtype=np.float32)
    if values.shape != (len(texts), policy.dimension):
        raise EmbeddingDimensionError(
            f"model returned shape {values.shape}, expected "
            f"({len(texts)}, {policy.dimension})"
        )
    return values


_RERANKER: Any = None
_RERANKER_NAME: str | None = None


def rerank_scores(model_name: str, query: str, texts: Sequence[str]) -> list[float]:
    """Relevance of each text to the query from a cross-encoder (higher =
    more relevant). In-process and CPU-only, like the embedding seam:
    records nothing and sends nothing anywhere."""
    global _RERANKER, _RERANKER_NAME
    if not texts:
        return []
    with _encoder_in_use():
        with _MODEL_LOAD_LOCK:
            if _RERANKER is None or model_name != _RERANKER_NAME:
                from src.backend.common.encoders import (
                    RERANKER_SPECS,
                    OnnxCrossEncoder,
                )

                spec = RERANKER_SPECS.get(model_name)
                if spec is None:
                    raise ProviderUnavailableError(
                        f"no ONNX build registered for {model_name}"
                    )
                _RERANKER, _RERANKER_NAME = OnnxCrossEncoder(spec), model_name
            model = _RERANKER
        scores = model.predict([(query, text) for text in texts])
    return [float(score) for score in scores]


def embed_query(text: str) -> list[float]:
    return embed_texts([text], kind="query")[0]


def embed_chunks(texts: Sequence[str]) -> np.ndarray:
    return _embed_array(texts, kind="document")
