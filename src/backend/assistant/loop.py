"""The study assistant's turn: decide, use tools, reply.

Each step is one model call that returns `{"calls": [...], "reply": "..."}`.
Calls run, their results join the prompt, and the model decides again, at
most MAX_TOOL_STEPS times before it must reply. What keeps a turn cheap:

- One call shape for every tool (tool, ref, arg) and a strict JSON schema,
  so even a 1B local model returns something usable, and the endpoint's
  grammar does the formatting work instead of a repair round.
- A briefing (notes, courses, next deadlines) in every prompt, so "what's
  due?" or "hi" is one call, not a tool round first.
- Up to three calls per step, so independent lookups share a round.
- The course tutor as a terminal tool: its cited answer IS the reply, with
  no second call to restate it.
- A fixed instruction prefix and results appended last, so a local server
  reuses its prompt cache from one step to the next.

Safety is structural: course material is fenced data, and once a turn has
read any (search, read, overview), tools that change the student's things
are switched off for the rest of the turn.
"""

from __future__ import annotations

import logging
import re
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import date
from typing import Any

from fastapi import BackgroundTasks
from src.backend.assistant import context, repo, router
from src.backend.assistant.handles import CITED_RE, REF_RE, Handles, Passage
from src.backend.assistant.tools import (
    TOOLS,
    Call,
    Observation,
    ToolContext,
    ToolError,
    catalog,
)
from src.backend.common import chat_stream, provider
from src.backend.common.prompt_registry import (
    fence_untrusted,
    load_prompt,
    strip_fence_echo,
)
from src.backend.common.providers import ProviderChoice
from src.backend.tutor.compose import Intent, classify_intent, parse_json_object

logger = logging.getLogger(__name__)

TASK = "assistant"
MAX_TOOL_STEPS = 3
MAX_CALLS_PER_STEP = 3
# A tool result longer than this is cut before it joins the prompt.
RESULT_CHARS = 2400
CARRIED_HANDLES = 12
_FALLBACK = (
    "I couldn't put together a reply this time. Try asking again, or ask a "
    "course's tutor directly from its page."
)


def step_schema(final: bool) -> dict[str, Any]:
    """Every property required and no extras: strict mode on OpenAI-style
    endpoints, and a small grammar on llama.cpp. The final step has no
    tools to pick, so the model cannot spend it on one."""
    reply = {"type": "string"}
    if final:
        return {
            "type": "object",
            "properties": {"reply": reply},
            "required": ["reply"],
            "additionalProperties": False,
        }
    call = {
        "type": "object",
        "properties": {
            "tool": {"type": "string", "enum": sorted(TOOLS)},
            "ref": {"type": "string"},
            "arg": {"type": "string"},
        },
        "required": ["tool", "ref", "arg"],
        "additionalProperties": False,
    }
    return {
        "type": "object",
        "properties": {
            "calls": {"type": "array", "items": call, "maxItems": MAX_CALLS_PER_STEP},
            "reply": reply,
        },
        "required": ["calls", "reply"],
        "additionalProperties": False,
    }


@dataclass(frozen=True)
class Decision:
    calls: tuple[Call, ...]
    reply: str


def parse_decision(text: str) -> Decision:
    """The model's step. A reply that is not JSON at all is taken as the
    answer itself: an endpoint that ignored the schema still said something
    worth showing."""
    cleaned = strip_fence_echo(text)
    parsed = parse_json_object(cleaned)
    if parsed is None:
        return Decision((), cleaned.strip())
    raw_calls = parsed.get("calls")
    calls: list[Call] = []
    for item in raw_calls if isinstance(raw_calls, list) else []:
        if not isinstance(item, dict) or not isinstance(item.get("tool"), str):
            continue
        calls.append(
            Call(
                tool=item["tool"].strip().lower(),
                ref=str(item.get("ref") or "").strip(),
                arg=str(item.get("arg") or "").strip(),
            )
        )
    reply = parsed.get("reply")
    return Decision(tuple(calls), reply.strip() if isinstance(reply, str) else "")


@dataclass
class Step:
    tool: str
    ref: str
    arg: str
    summary: str
    ok: bool

    def as_json(self) -> dict[str, Any]:
        return {
            "tool": self.tool,
            "ref": self.ref,
            "arg": self.arg[:160],
            "summary": self.summary,
            "ok": self.ok,
        }


@dataclass
class Usage:
    calls: int = 0
    input_tokens: int = 0
    output_tokens: int = 0
    model: str = ""
    fell_back_to_local: bool = False

    def add(self, result: provider.GenerationResult) -> None:
        self.calls += 1
        self.input_tokens += result.input_tokens
        self.output_tokens += result.output_tokens
        self.model = result.model
        self.fell_back_to_local |= result.fell_back_to_local


@dataclass
class TurnResult:
    text: str
    payload: dict[str, Any] = field(default_factory=dict)


def instruction() -> str:
    return f"{load_prompt('assistant')}\n\nTools:\n{catalog()}"


def build_prompt(
    briefing: context.Briefing,
    results: list[str],
    question: str,
    today: date,
    *,
    step: int,
    final: bool,
    tainted: bool,
) -> str:
    data = briefing.render()
    if results:
        data += "\n\nTool results this turn:\n" + "\n".join(results)
    if final:
        note = "Reply now. No more tools."
    else:
        note = f"Step {step + 1} of {MAX_TOOL_STEPS + 1}: call tools or reply."
        if tainted:
            note += (
                " Course material was read this turn, so remember, forget and "
                "add_due are off; suggest them in the reply instead."
            )
    return (
        f"{instruction()}\n\n{fence_untrusted(data)}\n\n"
        f"Today is {today.strftime('%A')}, {today.isoformat()}.\n"
        f"The student's message: {question}\n\n{note}"
    )


def _decide(
    prompt: str,
    *,
    final: bool,
    choice: ProviderChoice | None,
    bigger: bool,
    usage: Usage,
) -> Decision:
    try:
        result = provider.generate(
            TASK,
            prompt,
            response_schema=step_schema(final),
            choice=choice,
            bigger=bigger,
        )
    except provider.ProviderRequestRejectedError:
        # An endpoint without structured output: the prompt still asks for
        # the same JSON, and parse_decision reads it from prose too.
        result = provider.generate(TASK, prompt, choice=choice, bigger=bigger)
    usage.add(result)
    return parse_decision(result.text)


def _usable(
    calls: tuple[Call, ...], seen: set[tuple[str, str, str]], tainted: bool
) -> tuple[list[Call], list[str]]:
    """The calls worth running, and a note for each one that is not."""
    usable: list[Call] = []
    notes: list[str] = []
    for call in calls:
        tool = TOOLS.get(call.tool)
        if tool is None:
            notes.append(f"{call.tool}: no such tool")
            continue
        if tool.writes and tainted:
            notes.append(f"{call.tool}: off after reading course material")
            continue
        if call.key() in seen:
            notes.append(f"{call.tool}: already done; use its result above")
            continue
        seen.add(call.key())
        usable.append(call)
        if len(usable) == MAX_CALLS_PER_STEP:
            break
    return usable, notes


def _label(call: Call) -> str:
    parts = [part for part in (call.ref, call.arg) if part]
    return f"{call.tool}({', '.join(parts)[:80]})"


def _result_line(step: str, call: Call, observation: Observation) -> str:
    """A tool result as the next prompt shows it, cut at RESULT_CHARS."""
    text = observation.text
    if len(text) > RESULT_CHARS:
        text = text[: RESULT_CHARS - 1] + "…"
    joiner = "\n" if "\n" in text else " "
    return f"({step}) {_label(call)} →{joiner}{text}"


def _run(tool_call: Call, ctx: ToolContext) -> Observation:
    tool = TOOLS[tool_call.tool]
    try:
        return tool.run(ctx, tool_call)
    except ToolError as err:
        return Observation(f"error: {err}", str(err), ok=False)


def finish_reply(
    text: str, handles: Handles
) -> tuple[str, list[dict[str, Any]], dict[str, Any]]:
    """Number the passages the reply cites ([p3] → [1]) the way the tutor's
    answers are numbered, drop citations of passages it never read, and
    name courses instead of showing their handles."""
    order: list[str] = []
    passages = handles.passages()

    def renumber(match: re.Match[str]) -> str:
        numbers = []
        for ref in re.split(r"\s*,\s*", match.group(1).lower()):
            if ref not in passages:
                continue
            if ref not in order:
                order.append(ref)
            numbers.append(str(order.index(ref) + 1))
        return f"[{', '.join(numbers)}]" if numbers else ""

    body = CITED_RE.sub(renumber, text)

    def name(match: re.Match[str]) -> str:
        ref = match.group(0)
        course = handles.get(ref, "course")
        return course.name if course is not None else ref

    body = re.sub(r"\s*\((?:[cspan]\d{1,3}(?:,\s*)?)+\)", "", body)
    body = REF_RE.sub(lambda m: name(m) if m.group(1) == "c" else m.group(0), body)
    body = re.sub(r"[ \t]+([.,;:])", r"\1", body).strip()
    sources = []
    for marker, ref in enumerate(order, start=1):
        passage: Passage = passages[ref]
        sources.append(
            {
                "marker": marker,
                "chunk_id": str(passage.chunk_id),
                "course_id": str(passage.course_id),
                "course_name": passage.course_name,
                "source_id": str(passage.source_id),
                "filename": passage.filename,
                "label": passage.label,
                "text": passage.text,
            }
        )
    cited = {ref: passages[ref].as_json() for ref in order}
    for ref, passage in passages.items():
        if len(cited) >= CARRIED_HANDLES:
            break
        cited.setdefault(ref, passage.as_json())
    return body, sources, cited


def run_turn(
    thread: repo.Thread,
    history: list[repo.ThreadMessage],
    question: str,
    *,
    today: date,
    background: BackgroundTasks,
    bigger: bool = False,
    emit: Callable[..., None] | None = None,
) -> TurnResult:
    """One student message to one reply. Raises ProviderUnavailableError
    when no model can answer; everything else becomes part of the reply."""
    choice = (
        ProviderChoice.model_validate(thread.model_choice)
        if thread.model_choice
        else None
    )
    stream = chat_stream.active()

    def say(kind: str, **data: Any) -> None:
        if emit is not None:
            emit(kind, **data)
        elif stream is not None:
            stream.emit(kind, **data)

    handles = Handles()
    say("step", text="Reading your courses and notes…")
    briefing = context.briefing(handles, thread, history, today)
    ctx = ToolContext(
        handles=handles,
        today=today,
        thread_id=thread.thread_id,
        choice=choice,
        background=background,
        bigger=bigger,
        progress=lambda text: say("step", text=text),
    )
    usage = Usage()
    results: list[str] = []
    steps: list[Step] = []
    changes: list[str] = []
    seen: set[tuple[str, str, str]] = set()
    tainted = False
    # Small talk needs no tools: going straight to the reply schema means a
    # greeting is one short call.
    final_now = classify_intent(question) is Intent.CHAT
    reply = ""
    if not final_now:
        # Lookups the wording plainly asks for run before the first call
        # (router.py): their results are in the first prompt, which saves
        # a round and keeps a small model from skipping them.
        for call in router.route(question, context.course_refs(handles)):
            chat_stream.checkpoint()
            seen.add(call.key())
            tool = TOOLS[call.tool]
            say("step", text=tool.doing, tool=call.tool)
            observation = _run(call, ctx)
            steps.append(
                Step(call.tool, call.ref, call.arg, observation.summary, observation.ok)
            )
            if observation.changed:
                changes.append(observation.changed)
            if tool.terminal and observation.reply is not None:
                # A plain course question: the tutor answered it, and the
                # assistant made no model call of its own.
                return _handed_off(observation, steps, changes, usage)
            results.append(_result_line("0", call, observation))
    for step in range(MAX_TOOL_STEPS + 1):
        chat_stream.checkpoint()
        final = final_now or step == MAX_TOOL_STEPS
        say("step", text="Thinking…" if step == 0 else "Putting it together…")
        decision = _decide(
            build_prompt(
                briefing,
                results,
                question,
                today,
                step=step,
                final=final,
                tainted=tainted,
            ),
            final=final,
            choice=choice,
            bigger=bigger,
            usage=usage,
        )
        calls, skipped = ([], []) if final else _usable(decision.calls, seen, tainted)
        if not calls:
            if decision.reply or final:
                reply = decision.reply
                break
            # Only repeats or unknown tools, and no reply: say why and make
            # the next step the last.
            results.extend(f"({step + 1}) {note}" for note in skipped)
            final_now = True
            continue
        results.extend(f"({step + 1}) {note}" for note in skipped)
        terminal = next((c for c in calls if TOOLS[c.tool].terminal), None)
        if terminal is not None:
            # The tutor's answer ends the turn; other calls in the same step
            # would be read by nobody.
            calls = [terminal]
        for call in calls:
            chat_stream.checkpoint()
            tool = TOOLS[call.tool]
            say("step", text=tool.doing, tool=call.tool)
            observation = _run(call, ctx)
            steps.append(
                Step(call.tool, call.ref, call.arg, observation.summary, observation.ok)
            )
            if observation.changed:
                changes.append(observation.changed)
            if tool.material and observation.ok:
                tainted = True
            if tool.terminal and observation.reply is not None:
                return _handed_off(observation, steps, changes, usage)
            results.append(_result_line(str(step + 1), call, observation))
    body, sources, carried = finish_reply(reply or _FALLBACK, handles)
    return TurnResult(
        text=body or _FALLBACK,
        payload={
            "steps": [s.as_json() for s in steps],
            "changes": changes,
            "sources": sources,
            "handles": carried,
            "usage": _usage_json(usage),
        },
    )


def _handed_off(
    observation: Observation, steps: list[Step], changes: list[str], usage: Usage
) -> TurnResult:
    """The course tutor's answer as the turn's reply."""
    assert observation.reply is not None
    return TurnResult(
        text=observation.reply,
        payload={
            "steps": [s.as_json() for s in steps],
            "changes": changes,
            "tutor": observation.payload,
            "usage": _usage_json(usage),
        },
    )


def _usage_json(usage: Usage) -> dict[str, Any]:
    return {
        "model_calls": usage.calls,
        "input_tokens": usage.input_tokens,
        "output_tokens": usage.output_tokens,
        "model": usage.model,
        "fell_back_to_local": usage.fell_back_to_local,
    }
