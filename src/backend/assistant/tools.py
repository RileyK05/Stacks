"""What the study assistant can do, and how each tool answers it.

Every tool takes the same two strings, `ref` (a handle: c1, s4, p2, n1) and
`arg` (free text), so one flat call shape fits every endpoint's strict JSON
schema and a 1B model never has to build nested arguments.

Results are written for a model to read cheaply: one line per item, short
handles instead of ids, snippets cut at a word near SNIPPET_CHARS, and
`read` for the rest. Each tool also says, in a few words, what it did, for
the student's view of the steps.

Three properties are declared, not remembered by the loop:
- `material`: the result carries uploaded course text, which is untrusted.
  Once any has been read, `writes` tools only propose (permissions.py): the
  student sees an approval card, so text in a file can never make the
  assistant add a deadline or a note by itself.
- `writes`: the tool changes something the student owns. Each has a
  `describe` that words the call as an approval card and checks it, so a
  bad call is an error for the model, not a broken card for the student.
- `terminal`: the tool's result is the reply (the course tutor's answer).

A tool can also return `navigate`, a page in the app to open (`open`, and
`make` opening what it made): this is how the assistant works in the app's
UI rather than only describing it.
"""

from __future__ import annotations

import re
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from datetime import date, timedelta
from typing import Any
from uuid import UUID

from fastapi import BackgroundTasks
from pydantic import ValidationError
from src.backend import ports
from src.backend.artifacts.content import KINDS as MATERIAL_KINDS
from src.backend.assistant import repo
from src.backend.assistant.handles import Handles, Passage
from src.backend.common import artifacts_repo, assessments, sources_repo
from src.backend.common.db import connection
from src.backend.common.embeddings_config import load_embedding_policy
from src.backend.common.providers import ProviderChoice
from src.backend.common.queries import get
from src.backend.common.schemas.assessments import AssessmentCreate
from src.backend.retrieval import funnel
from src.backend.retrieval.config import load_retrieval_policy
from src.backend.retrieval.labels import candidate_label
from src.backend.student_model import inspection

SNIPPET_CHARS = 220
READ_CHARS = 1400
SEARCH_PER_COURSE = 3
SEARCH_TOTAL = 6
MAX_SEARCH_COURSES = 6
LIST_LIMIT = 12
SELECTION_CHARS = 1200
DUE_DEFAULT_DAYS = 14
DUE_MAX_DAYS = 120
PLAN_MAX_DAYS = 21

# How much an assessment kind weighs when no weight is set, and how much
# preparing for it is worth relative to its weight.
_KIND_EFFORT = {
    "exam": 1.5,
    "project": 1.2,
    "paper": 1.2,
    "presentation": 1.0,
    "quiz": 0.8,
    "assignment": 0.8,
    "participation": 0.2,
    "other": 0.6,
}
_DEFAULT_WEIGHT = 10.0


@dataclass(frozen=True)
class CourseInfo:
    course_id: UUID
    name: str


@dataclass(frozen=True)
class MaterialInfo:
    """A saved material (guide, quiz, flashcards…) in a course."""

    course_id: UUID
    artifact_id: UUID
    title: str
    kind: str


@dataclass(frozen=True)
class Call:
    tool: str
    ref: str = ""
    arg: str = ""

    def key(self) -> tuple[str, str, str]:
        return (self.tool, self.ref.strip().lower(), " ".join(self.arg.split()).lower())


@dataclass
class Observation:
    """What a tool returns: `text` for the model, `summary` for the
    student, and anything the reply can cite or show."""

    text: str
    summary: str
    ok: bool = True
    # For a terminal tool: the reply and what goes in its payload.
    reply: str | None = None
    payload: dict[str, Any] = field(default_factory=dict)
    # Something the student owns changed (a note, a deadline).
    changed: str | None = None
    # A page of the app to open: {"href": ..., "label": ...}.
    navigate: dict[str, str] | None = None


@dataclass
class ToolContext:
    handles: Handles
    today: date
    thread_id: UUID
    choice: ProviderChoice | None
    background: BackgroundTasks
    bigger: bool = False
    # The course a terminal handoff chose, for the UI's progress line.
    progress: Callable[[str], None] = lambda _text: None
    # Text the student selected on the page they asked from.
    selection: str = ""


@dataclass(frozen=True)
class Tool:
    name: str
    usage: str
    summary: str
    run: Callable[[ToolContext, Call], Observation]
    # What the student sees while it runs.
    doing: str
    material: bool = False
    writes: bool = False
    terminal: bool = False
    # What the app tells the student the tool does (the summary is written
    # for the model, in handles and argument names).
    explain: str = ""
    # For a `writes` tool: the call as an approval card says it. Raises
    # ToolError for a call that could not run.
    describe: Callable[[ToolContext, Call], str] | None = None


class ToolError(ValueError):
    """A call the tool cannot do as asked. Its message goes back to the model
    so it can correct the call, and costs a line, not a failed turn."""


def _one_line(text: str) -> str:
    return " ".join(text.split())


def snippet(text: str, limit: int = SNIPPET_CHARS) -> str:
    flat = _one_line(text)
    if len(flat) <= limit:
        return flat
    cut = flat[: limit - 1]
    return (cut.rsplit(" ", 1)[0] if " " in cut[limit // 2 :] else cut) + "…"


def _course(ctx: ToolContext, ref: str, *, required: bool) -> CourseInfo | None:
    if not ref.strip():
        if required:
            raise ToolError("name a course handle, like c1")
        return None
    course = ctx.handles.get(ref, "course")
    if course is None:
        raise ToolError(f"{ref} is not a course; use a handle from the course list")
    return course  # type: ignore[no-any-return]


def _courses(ctx: ToolContext) -> list[tuple[str, CourseInfo]]:
    from src.backend.assistant.context import course_refs

    return course_refs(ctx.handles)


def _ref_of(ctx: ToolContext, course: CourseInfo) -> str:
    return ctx.handles.add("course", course.course_id, course)


def _days(arg: str, default: int, ceiling: int) -> int:
    match = re.search(r"\d+", arg)
    if not match:
        lowered = arg.lower()
        if "month" in lowered:
            return min(31, ceiling)
        if "semester" in lowered or "term" in lowered:
            return ceiling
        return default
    return max(1, min(int(match.group()), ceiling))


def _when(today: date, due: date) -> str:
    days = (due - today).days
    if days == 0:
        return "today"
    if days == 1:
        return "tomorrow"
    if days < 0:
        return f"{-days}d ago"
    return f"in {days}d"


def _day(value: date) -> str:
    return value.strftime("%a %b ") + str(value.day)


# --- deadlines and grades --------------------------------------------------


def due(ctx: ToolContext, call: Call) -> Observation:
    days = _days(call.arg, DUE_DEFAULT_DAYS, DUE_MAX_DAYS)
    course = _course(ctx, call.ref, required=False)
    with connection() as conn:
        items = assessments.upcoming(conn, ctx.today, ctx.today + timedelta(days=days))
    if course is not None:
        items = [item for item in items if item.course_id == course.course_id]
    if not items:
        where = f" in {_ref_of(ctx, course)}" if course else ""
        return Observation(
            f"nothing dated is due in the next {days} days{where}",
            f"Nothing due in the next {days} days",
        )
    lines = []
    for item in items[:LIST_LIMIT]:
        assert item.due_date is not None
        info = CourseInfo(item.course_id, item.course_name)
        ref = ctx.handles.add("assessment", item.assessment_id, item)
        weight = f" {item.weight:g}%" if item.weight is not None else ""
        time = f" {item.due_time}" if item.due_time else ""
        lines.append(
            f"{ref} {_day(item.due_date)}{time} ({_when(ctx.today, item.due_date)}) "
            f"{_ref_of(ctx, info)} {item.title} [{item.kind}{weight}]"
        )
    more = len(items) - LIST_LIMIT
    if more > 0:
        lines.append(f"+{more} more")
    return Observation(
        "\n".join(lines),
        f"{len(items)} due in the next {days} days",
    )


def grades(ctx: ToolContext, call: Call) -> Observation:
    course = _course(ctx, call.ref, required=True)
    assert course is not None
    with connection() as conn:
        items = [
            item
            for item in assessments.list_assessments(conn, course.course_id)
            if item.status != "dismissed"
        ]
    if not items:
        return Observation(
            f"{_ref_of(ctx, course)} has no graded work listed",
            "No graded work listed",
        )
    standing = assessments.standing(items)
    lines = []
    for item in items[:LIST_LIMIT]:
        ref = ctx.handles.add("assessment", item.assessment_id, item)
        parts = [f"{ref} {item.title} [{item.kind}]"]
        if item.weight is not None:
            parts.append(f"weight {item.weight:g}%")
        if item.due_date is not None:
            parts.append(f"due {item.due_date.isoformat()}")
        if item.grade is not None:
            parts.append(f"grade {item.grade:g}%")
        elif item.status == "done":
            parts.append("done")
        lines.append(" · ".join(parts))
    if standing.current_percent is not None:
        lines.append(
            f"standing: {standing.current_percent:g}% over "
            f"{standing.graded_weight:g}% of {standing.total_weight:g}% graded"
        )
    else:
        lines.append("standing: nothing graded yet")
    return Observation("\n".join(lines), f"{len(items)} graded items")


def _parse_due(ctx: ToolContext, call: Call) -> tuple[CourseInfo, AssessmentCreate]:
    """`arg` is "title; YYYY-MM-DD; kind" (the kind is optional)."""
    course = _course(ctx, call.ref, required=True)
    assert course is not None
    parts = [part.strip() for part in call.arg.split(";")]
    found = re.search(r"\d{4}-\d{2}-\d{2}", call.arg)
    if not parts or not parts[0] or found is None:
        raise ToolError('write arg as "title; YYYY-MM-DD; kind"')
    title = parts[0] if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", parts[0]) else ""
    if not title:
        raise ToolError('write arg as "title; YYYY-MM-DD; kind"')
    kind = next(
        (p.lower() for p in parts[1:] if p.lower() in _KIND_EFFORT),
        "other",
    )
    try:
        payload = AssessmentCreate.model_validate(
            {"title": title, "kind": kind, "due_date": found.group()}
        )
    except ValidationError as err:
        raise ToolError(f"not a valid deadline: {err.errors()[0]['msg']}") from err
    return course, payload


def describe_due(ctx: ToolContext, call: Call) -> str:
    course, payload = _parse_due(ctx, call)
    assert payload.due_date is not None
    return (
        f"Add “{payload.title}” ({payload.kind}) due {_day(payload.due_date)} "
        f"to {course.name}"
    )


def add_due(ctx: ToolContext, call: Call) -> Observation:
    course, payload = _parse_due(ctx, call)
    with connection() as conn:
        created = assessments.create_assessment(conn, course.course_id, payload)
        conn.commit()
    ref = ctx.handles.add("assessment", created.assessment_id, created)
    assert created.due_date is not None
    return Observation(
        f"added {ref}: {created.title} [{created.kind}] due "
        f"{_day(created.due_date)} in {_ref_of(ctx, course)}",
        f"Added {created.title} to {course.name}",
        changed=f"Added “{created.title}” ({_day(created.due_date)}) to {course.name}",
    )


@dataclass(frozen=True)
class PlanItem:
    course_ref: str
    title: str
    kind: str
    due: date
    weight: float | None


def study_plan(
    today: date,
    items: Sequence[PlanItem],
    weak: dict[str, list[str]],
    days: int,
) -> list[str]:
    """One focus per day until each deadline, most urgent work first.

    Anything due tomorrow that has had no day yet gets today: by owed
    effort alone a 30% exam would out-score a 5% quiz every day until the
    quiz had passed unprepared. Otherwise a day goes to the item with the
    most preparation still owed per day left: (weight × how much its kind
    takes to prepare) / days until it is due, and each day an item gets
    lowers what it still owes. Weak topics of that course are rotated
    through its days."""
    owed = {
        index: (item.weight if item.weight is not None else _DEFAULT_WEIGHT)
        * _KIND_EFFORT.get(item.kind, 0.6)
        for index, item in enumerate(items)
    }
    given = dict.fromkeys(owed, 0)
    rotation: dict[str, int] = {}
    lines: list[str] = []
    for offset in range(days):
        day = today + timedelta(days=offset)
        live = [i for i, item in enumerate(items) if item.due > day]
        due_today = [item for item in items if item.due == day]
        note = (
            " — due today: " + ", ".join(f"{i.course_ref} {i.title}" for i in due_today)
            if due_today
            else ""
        )
        if not live:
            if due_today:
                lines.append(f"{_day(day)}: final check{note}")
            continue
        eve = [i for i in live if (items[i].due - day).days == 1 and not given[i]]
        chosen = max(
            eve or live, key=lambda i: owed[i] / max(1, (items[i].due - day).days)
        )
        item = items[chosen]
        owed[chosen] *= 0.75
        given[chosen] += 1
        topics = weak.get(item.course_ref) or []
        focus = ""
        if topics:
            start = rotation.get(item.course_ref, 0)
            picked = [
                topics[(start + n) % len(topics)] for n in range(min(2, len(topics)))
            ]
            rotation[item.course_ref] = start + len(picked)
            focus = " — focus: " + ", ".join(picked)
        lines.append(
            f"{_day(day)}: {item.course_ref} {item.title} "
            f"({_when(day, item.due)}){focus}{note}"
        )
    return lines


def plan(ctx: ToolContext, call: Call) -> Observation:
    days = _days(call.arg, 7, PLAN_MAX_DAYS)
    course = _course(ctx, call.ref, required=False)
    horizon = ctx.today + timedelta(days=max(days, DUE_DEFAULT_DAYS) * 2)
    with connection() as conn:
        upcoming = assessments.upcoming(conn, ctx.today, horizon)
        if course is not None:
            upcoming = [i for i in upcoming if i.course_id == course.course_id]
        weak: dict[str, list[str]] = {}
        items: list[PlanItem] = []
        for entry in upcoming:
            assert entry.due_date is not None
            info = CourseInfo(entry.course_id, entry.course_name)
            ref = _ref_of(ctx, info)
            if ref not in weak:
                weak[ref] = _weak_topics(conn, entry.course_id)
            items.append(
                PlanItem(ref, entry.title, entry.kind, entry.due_date, entry.weight)
            )
    if not items:
        return Observation(
            "nothing dated is coming up to plan around; ask what to study or "
            "suggest adding deadlines",
            "No deadlines to plan around",
        )
    lines = study_plan(ctx.today, items, weak, days)
    return Observation("\n".join(lines), f"Planned {len(lines)} days")


# --- course material -------------------------------------------------------


def _weak_topics(conn: Any, course_id: UUID, limit: int = 4) -> list[str]:
    measured = [
        target
        for target in inspection.targets(conn, course_id)
        if target.proficiency is not None
    ]
    measured.sort(key=lambda target: target.proficiency or 0)
    seen: list[str] = []
    for target in measured:
        if (target.proficiency or 0) >= 80 or target.topic in seen:
            continue
        seen.append(target.topic)
        if len(seen) >= limit:
            break
    return seen


def search(ctx: ToolContext, call: Call) -> Observation:
    from src.backend.tutor.answer import embed_search

    query = _one_line(call.arg)
    if not query:
        raise ToolError("say what to search for in arg")
    course = _course(ctx, call.ref, required=False)
    targets = [course] if course is not None else [c for _, c in _courses(ctx)]
    policy = load_retrieval_policy()
    found: list[tuple[CourseInfo, funnel.Candidate]] = []
    searched = 0
    embedding: list[float] | None = None
    embedded = False
    with connection() as conn:
        for info in targets[:MAX_SEARCH_COURSES]:
            if not funnel.has_searchable_passages(conn, info.course_id, None):
                continue
            if not embedded:
                embedding, embedded = embed_search(query), True
            result = funnel.retrieve(
                conn,
                info.course_id,
                query,
                policy,
                query_embedding=embedding,
                embedding_model=load_embedding_policy().model,
                mode="top_k",
            )
            searched += 1
            found.extend((info, c) for c in result.candidates[:SEARCH_PER_COURSE])
    if not searched:
        return Observation(
            "no course has searchable material yet",
            "No searchable material",
            ok=False,
        )
    # Ranks are normalized within each course, so interleave by rank rather
    # than letting one course's list crowd out another's.
    found.sort(key=lambda pair: -pair[1].rank)
    found = found[:SEARCH_TOTAL]
    if not found:
        return Observation(f'nothing matches "{query}"', "No matches")
    lines = []
    for info, candidate in found:
        window = candidate.text[candidate.window_start : candidate.window_end]
        passage = Passage(
            chunk_id=candidate.chunk_id,
            course_id=info.course_id,
            course_name=info.name,
            source_id=candidate.source_id,
            filename=candidate.source_filename,
            label=candidate_label(candidate),
            text=snippet(window or candidate.text, 400),
        )
        ref = ctx.handles.add("passage", candidate.chunk_id, passage)
        where = f"{passage.filename} {passage.label}".strip()
        lines.append(
            f"{ref} {_ref_of(ctx, info)} {where}: {snippet(window or candidate.text)}"
        )
    courses = {info.course_id for info, _ in found}
    return Observation(
        "\n".join(lines),
        f"{len(found)} passages from {len(courses)} "
        f"{'course' if len(courses) == 1 else 'courses'}",
    )


def read(ctx: ToolContext, call: Call) -> Observation:
    passage = ctx.handles.get(call.ref, "passage")
    if isinstance(passage, Passage):
        with connection() as conn:
            row = conn.execute(
                get("assistant", "read_passage"),
                {"chunk_id": passage.chunk_id, "course_id": passage.course_id},
            ).fetchone()
        if row is None:
            raise ToolError(f"{call.ref} is no longer in the course")
        return Observation(
            f"{call.ref.strip().lower()} {passage.filename} {passage.label}: "
            + snippet(row["text"], READ_CHARS),
            f"Read {passage.filename} {passage.label}".strip(),
        )
    source = ctx.handles.get(call.ref, "source")
    if source is not None:
        course_id, source_id, filename = source
        with connection() as conn:
            rows = conn.execute(
                get("assistant", "source_opening"),
                {"source_id": source_id, "course_id": course_id},
            ).fetchall()
        if not rows:
            raise ToolError(f"{call.ref} has no readable text yet")
        text = " ".join(row["text"] for row in rows)
        return Observation(
            f"{call.ref.strip().lower()} {filename} (opening): "
            + snippet(text, READ_CHARS),
            f"Read the start of {filename}",
        )
    material = ctx.handles.get(call.ref, "material")
    if isinstance(material, MaterialInfo):
        artifact = artifacts_repo.get_artifact(material.course_id, material.artifact_id)
        if artifact is None:
            raise ToolError(f"{call.ref} is no longer saved")
        return Observation(
            f"{call.ref.strip().lower()} {artifact.title} [{artifact.kind}]: "
            + snippet(" ".join(_strings(artifact.content)), READ_CHARS),
            f"Read {artifact.title}",
        )
    raise ToolError("read takes a passage (p1), source (s1) or material (m1) handle")


def _strings(value: Any) -> list[str]:
    """Every piece of text in a material's content, in order."""
    if isinstance(value, str):
        return [value]
    if isinstance(value, dict):
        return [text for item in value.values() for text in _strings(item)]
    if isinstance(value, list):
        return [text for item in value for text in _strings(item)]
    return []


def sources(ctx: ToolContext, call: Call) -> Observation:
    course = _course(ctx, call.ref, required=True)
    assert course is not None
    listed = sources_repo.list_sources(course.course_id)
    if not listed:
        return Observation(
            f"{_ref_of(ctx, course)} has no sources yet", "No sources yet"
        )
    lines = []
    for item in listed[: LIST_LIMIT * 2]:
        ref = ctx.handles.add(
            "source", item.source_id, (course.course_id, item.source_id, item.filename)
        )
        weeks = f" wk{','.join(map(str, item.weeks))}" if item.weeks else ""
        state = (
            ""
            if item.status == "indexed"
            else f" ({'failed' if item.status == 'failed' else 'still reading'})"
        )
        lines.append(f"{ref} {item.filename} [{item.source_type}]{weeks}{state}")
    more = len(listed) - LIST_LIMIT * 2
    if more > 0:
        lines.append(f"+{more} more")
    return Observation("\n".join(lines), f"{len(listed)} sources")


def overview(ctx: ToolContext, call: Call) -> Observation:
    course = _course(ctx, call.ref, required=True)
    assert course is not None
    with connection() as conn:
        row = conn.execute(
            get("assistant", "course_overview"), {"course_id": course.course_id}
        ).fetchone()
    if row is None or not row["summary"].strip():
        return Observation(
            f"{_ref_of(ctx, course)} has no overview yet (its sources may still "
            "be reading); search it instead",
            "No overview yet",
        )
    concepts = row["key_concepts"] if isinstance(row["key_concepts"], list) else []
    text = snippet(row["summary"], 900)
    if concepts:
        text += "\nkey concepts: " + ", ".join(str(c) for c in concepts[:12])
    return Observation(text, f"Read the {course.name} overview")


def progress(ctx: ToolContext, call: Call) -> Observation:
    course = _course(ctx, call.ref, required=True)
    assert course is not None
    with connection() as conn:
        targets = inspection.targets(conn, course.course_id)
    measured = [t for t in targets if t.proficiency is not None]
    if not measured:
        return Observation(
            f"no practice recorded in {_ref_of(ctx, course)} yet; a quiz from the "
            "course tutor starts the record",
            "No practice recorded yet",
        )
    measured.sort(key=lambda t: t.proficiency or 0)
    lines = [
        f"{t.topic} ({t.capability}): {t.proficiency}% over {t.observations} "
        f"answers{'' if t.independent_items else ', all with help'}"
        for t in measured[:LIST_LIMIT]
    ]
    return Observation(
        "weakest first:\n" + "\n".join(lines), f"{len(measured)} topics measured"
    )


# --- memory ----------------------------------------------------------------


def remember(ctx: ToolContext, call: Call) -> Observation:
    course = _course(ctx, call.ref, required=False)
    try:
        note = repo.add_note(call.arg, course_id=course.course_id if course else None)
    except ValueError as err:
        raise ToolError(str(err)) from err
    ref = ctx.handles.add("note", note.note_id, note)
    return Observation(
        f"saved {ref}: {note.text}",
        "Saved a note",
        changed=f"Remembered: {note.text}",
    )


def describe_remember(ctx: ToolContext, call: Call) -> str:
    course = _course(ctx, call.ref, required=False)
    text = _one_line(call.arg)
    if not text:
        raise ToolError("say what to remember in arg")
    return f"Remember: {text}" + (f" (for {course.name})" if course else "")


def _note(ctx: ToolContext, ref: str) -> repo.Note:
    note = ctx.handles.get(ref, "note")
    if not isinstance(note, repo.Note):
        raise ToolError("forget takes a note handle, like n1")
    return note


def describe_forget(ctx: ToolContext, call: Call) -> str:
    return f"Forget: {_note(ctx, call.ref).text}"


def forget(ctx: ToolContext, call: Call) -> Observation:
    note = _note(ctx, call.ref)
    repo.delete_note(note.note_id)
    return Observation(
        f"deleted {call.ref.strip().lower()}",
        "Deleted a note",
        changed=f"Forgot: {note.text}",
    )


# --- the course tutor -------------------------------------------------------


def _ask_tutor(ctx: ToolContext, course: CourseInfo, request: str) -> tuple[UUID, Any]:
    """One turn of this thread's chat with the course's tutor. Text the
    student selected on a page of this course goes with the request, so
    "explain this" reaches the tutor with the "this"."""
    from fastapi import HTTPException
    from src.backend.api import conversations as course_chats
    from src.backend.common import conversations_repo

    here = ctx.handles.get("here", "course")
    if ctx.selection and isinstance(here, CourseInfo) and here == course:
        request = (
            f"{request}\n\nThe passage I selected:\n"
            f'"{snippet(ctx.selection, SELECTION_CHARS)}"'
        )
    conversation_id = repo.course_chat(ctx.thread_id, course.course_id)
    if conversation_id is None:
        created = conversations_repo.create(course.course_id, "From your assistant")
        conversation_id = created.conversation_id
        repo.link_course_chat(ctx.thread_id, course.course_id, conversation_id)
    try:
        turn = course_chats.send_message(
            course.course_id,
            conversation_id,
            course_chats.SendMessage(question=request[:2000], bigger_model=ctx.bigger),
            ctx.background,
        )
    except HTTPException as err:
        if err.status_code in (402, 503):
            raise
        raise ToolError(str(err.detail)) from err
    return conversation_id, turn


def tutor(ctx: ToolContext, call: Call) -> Observation:
    """Hand the request to the course's own tutor: a grounded, cited answer,
    or a quiz, study guide, mind map or flashcards that open in the course
    workspace. Its answer is the reply, so no second model call restates it."""
    course = _course(ctx, call.ref, required=True)
    assert course is not None
    request = call.arg.strip()
    if not request:
        raise ToolError("say what to ask the course tutor in arg")
    ctx.progress(f"Asking the {course.name} tutor…")
    conversation_id, turn = _ask_tutor(ctx, course, request)
    reply = turn.reply
    answer = reply.answer
    payload: dict[str, Any] = {
        "course_id": str(course.course_id),
        "course_name": course.name,
        "conversation_id": str(conversation_id),
        "message_id": reply.message_id,
        "no_match": reply.no_match,
        "answer": answer.model_dump(mode="json") if answer is not None else None,
    }
    return Observation(
        snippet(reply.text, 600),
        f"Asked the {course.name} tutor",
        reply=reply.text,
        payload=payload,
    )


# --- working in the app --------------------------------------------------------

# A course page's parts, by the words a student (or model) uses for them.
_COURSE_VIEWS: dict[str, tuple[str, str]] = {
    "chat": ("", ""),
    "tutor": ("", ""),
    "sources": ("?tab=sources", "files"),
    "files": ("?tab=sources", "files"),
    "materials": ("?tab=artifacts", "saved materials"),
    "saved": ("?tab=artifacts", "saved materials"),
    "artifacts": ("?tab=artifacts", "saved materials"),
    "deadlines": ("?tab=assessments", "deadlines and grades"),
    "assessments": ("?tab=assessments", "deadlines and grades"),
    "grades": ("?tab=assessments", "deadlines and grades"),
    "memory": ("?tab=memory", "memory"),
    "browser": ("?tab=browser", "browser"),
    "progress": ("/progress", "progress"),
}
_APP_PAGES: dict[str, tuple[str, str]] = {
    "home": ("/", "My courses"),
    "courses": ("/", "My courses"),
    "assistant": ("/assistant", "the Assistant"),
    "settings": ("/settings", "Settings"),
    "trash": ("/trash", "Trash"),
}
# The web app has no course browser and no Settings page: what a student
# means by "settings" there (their plan, keys and password) is Account.
_WEB_ONLY_PAGES: dict[str, tuple[str, str]] = {
    "settings": ("/account", "your Account"),
    "account": ("/account", "your Account"),
    "today": ("/today", "Today"),
}
_DESKTOP_ONLY_VIEWS = frozenset({"browser"})


def _on_web() -> bool:
    return ports.active().name == "web"


def app_pages() -> dict[str, tuple[str, str]]:
    """The app-level pages `open` reaches in this edition."""
    return {**_APP_PAGES, **_WEB_ONLY_PAGES} if _on_web() else _APP_PAGES


def course_views() -> dict[str, tuple[str, str]]:
    """A course page's parts that exist in this edition."""
    if not _on_web():
        return _COURSE_VIEWS
    return {k: v for k, v in _COURSE_VIEWS.items() if k not in _DESKTOP_ONLY_VIEWS}


# The names the catalog teaches; the dictionaries also take synonyms.
OPEN_PAGES = (
    "sources|materials|deadlines|progress|memory, or with no ref home|settings|trash"
)


def _first_word(arg: str) -> str:
    match = re.search(r"[a-z]+", arg.lower())
    return match.group() if match else ""


def open_page(ctx: ToolContext, call: Call) -> Observation:
    """Open a page of the app for the student. Changes nothing, so it needs
    no approval; after course text was read, the loop shows it as a link
    instead of following it."""
    ref = ctx.handles.resolve(call.ref)
    word = _first_word(call.arg)
    pages = app_pages()
    if not ref:
        if word in pages:
            href, label = pages[word]
            return Observation(
                f"opened {label}",
                f"Opened {label}",
                navigate={"href": href, "label": label},
            )
        raise ToolError(f"name a handle, or arg={'|'.join(pages)}")
    kind = ctx.handles.kind_of(ref)
    value = ctx.handles.get(ref, kind) if kind else None
    if isinstance(value, CourseInfo):
        suffix, part = course_views().get(word, ("", ""))
        href = f"/courses/{value.course_id}{suffix}"
        label = f"{value.name} {part}".strip() if part else value.name
    elif kind == "source" and isinstance(value, tuple):
        course_id, source_id, filename = value
        href, label = f"/courses/{course_id}/sources/{source_id}", filename
    elif isinstance(value, Passage):
        href = (
            f"/courses/{value.course_id}/sources/{value.source_id}"
            f"?chunk={value.chunk_id}"
        )
        label = f"{value.filename} {value.label}".strip()
    elif isinstance(value, MaterialInfo):
        href = f"/courses/{value.course_id}/artifacts/{value.artifact_id}"
        label = value.title
    else:
        raise ToolError("open takes a course, source, passage or material handle")
    return Observation(
        f"opened {ref}: {label}",
        f"Opened {label}",
        navigate={"href": href, "label": label},
    )


def materials(ctx: ToolContext, call: Call) -> Observation:
    course = _course(ctx, call.ref, required=True)
    assert course is not None
    listed = [
        a
        for a in artifacts_repo.list_artifacts(course.course_id)
        if a.kind in MATERIAL_KINDS
    ]
    if not listed:
        return Observation(
            f"{_ref_of(ctx, course)} has no saved materials yet; make can create one",
            "No saved materials yet",
        )
    lines = []
    for item in listed[:LIST_LIMIT]:
        info = MaterialInfo(course.course_id, item.artifact_id, item.title, item.kind)
        ref = ctx.handles.add("material", item.artifact_id, info)
        lines.append(
            f"{ref} {item.title} [{item.kind}] updated {_day(item.updated_at.date())}"
        )
    more = len(listed) - LIST_LIMIT
    if more > 0:
        lines.append(f"+{more} more")
    return Observation("\n".join(lines), f"{len(listed)} saved materials")


def describe_make(ctx: ToolContext, call: Call) -> str:
    course = _course(ctx, call.ref, required=True)
    assert course is not None
    request = _one_line(call.arg)
    if not request:
        raise ToolError("say what to make in arg, like: a study guide on eigenvalues")
    return f"Make {snippet(request, 120)} in {course.name}"


def _save_first_item(course_id: UUID, message_id: UUID) -> MaterialInfo:
    """Save the tutor's first workspace item as a material, through the
    same path as the Save button, so its citations and history match."""
    from fastapi import HTTPException
    from src.backend.api import artifacts as artifacts_api

    try:
        saved = artifacts_api.save_from_message(
            course_id, artifacts_api.FromMessage(message_id=message_id)
        )
    except HTTPException as err:
        raise ToolError(f"could not save it: {err.detail}") from err
    return MaterialInfo(course_id, UUID(saved.artifact_id), saved.title, saved.kind)


def make(ctx: ToolContext, call: Call) -> Observation:
    """Have the course tutor build a study guide, quiz, flashcards, slides
    or mind map from the course material, save it, and open it."""
    describe_make(ctx, call)
    course = _course(ctx, call.ref, required=True)
    assert course is not None
    ctx.progress(f"The {course.name} tutor is making it…")
    _, turn = _ask_tutor(ctx, course, _one_line(call.arg))
    reply = turn.reply
    answer = reply.answer
    if answer is None or not answer.workspace or reply.no_match:
        return Observation(
            "the tutor made nothing to save; it said: " + snippet(reply.text, 300),
            "Nothing to save",
            ok=False,
        )
    saved = _save_first_item(course.course_id, UUID(reply.message_id))
    ref = ctx.handles.add("material", saved.artifact_id, saved)
    return Observation(
        f"saved {ref}: {saved.title} [{saved.kind}] in {_ref_of(ctx, course)}, "
        "and opened it for the student",
        f"Made {saved.title}",
        changed=f"Made “{saved.title}” in {course.name}",
        navigate={
            "href": f"/courses/{course.course_id}/artifacts/{saved.artifact_id}",
            "label": saved.title,
        },
    )


TOOLS: dict[str, Tool] = {
    tool.name: tool
    for tool in (
        Tool(
            "due",
            "due(arg=days?, ref=course?)",
            "dated deadlines coming up, all courses unless ref",
            due,
            "Checking your deadlines…",
            explain="Lists what is due soon, in every course or one.",
        ),
        Tool(
            "plan",
            "plan(arg=days?, ref=course?)",
            "a day-by-day study plan from deadlines and weak topics",
            plan,
            "Building a study plan…",
            explain="Builds a day-by-day plan from your deadlines and weakest topics.",
        ),
        Tool(
            "grades",
            "grades(ref=course)",
            "graded work, weights, grades and standing",
            grades,
            "Reading your grades…",
            explain="Reads a course's graded work, weights and your standing.",
        ),
        Tool(
            "search",
            "search(arg=query, ref=course?)",
            "passages from course material, all courses unless ref",
            search,
            "Searching your course material…",
            material=True,
            explain="Finds passages in your course files, across every course.",
        ),
        Tool(
            "read",
            "read(ref=passage|source|material)",
            "more of a passage, the start of a source, or a saved material",
            read,
            "Reading…",
            material=True,
            explain="Reads more of a passage, file or saved material.",
        ),
        Tool(
            "sources",
            "sources(ref=course)",
            "the files in a course",
            sources,
            "Listing course files…",
            explain="Lists the files in a course.",
        ),
        Tool(
            "materials",
            "materials(ref=course)",
            "the study guides, quizzes and flashcards saved in a course",
            materials,
            "Listing saved materials…",
            explain="Lists the guides, quizzes and flashcards saved in a course.",
        ),
        Tool(
            "open",
            "open(ref=course|source|passage|material, arg=page?)",
            f"open it in the app for the student; arg picks a page: {OPEN_PAGES}",
            open_page,
            "Opening it…",
            explain="Opens a course, file, passage or material in the app for you.",
        ),
        Tool(
            "overview",
            "overview(ref=course)",
            "what a course covers and its key concepts",
            overview,
            "Reading the course overview…",
            material=True,
            explain="Reads what a course covers and its key ideas.",
        ),
        Tool(
            "progress",
            "progress(ref=course)",
            "practice results by topic, weakest first",
            progress,
            "Checking your progress…",
            explain="Reads your practice results, weakest topics first.",
        ),
        Tool(
            "remember",
            "remember(arg=fact, ref=course?)",
            "keep a lasting fact about the student (goal, preference)",
            remember,
            "Saving a note…",
            writes=True,
            explain="Keeps a goal or preference you tell it, in your notes.",
            describe=describe_remember,
        ),
        Tool(
            "forget",
            "forget(ref=note)",
            "delete a note",
            forget,
            "Deleting a note…",
            writes=True,
            explain="Deletes one of its notes.",
            describe=describe_forget,
        ),
        Tool(
            "add_due",
            'add_due(arg="title; YYYY-MM-DD; kind", ref=course)',
            "add a deadline the student gave you",
            add_due,
            "Adding a deadline…",
            writes=True,
            explain="Adds a deadline you give it to a course.",
            describe=describe_due,
        ),
        Tool(
            "make",
            "make(arg=request, ref=course)",
            "build a study guide, quiz, flashcards, slides or mind map from "
            "the course material, save it and open it",
            make,
            "Making it…",
            writes=True,
            explain=(
                "Has the course tutor build a guide, quiz or flashcards from "
                "your files, saves it, and opens it."
            ),
            describe=describe_make,
        ),
        Tool(
            "tutor",
            "tutor(arg=request, ref=course)",
            "the course's tutor answers from its material with citations, or "
            "quizzes the student in its chat. Ends the turn",
            tutor,
            "Asking the course tutor…",
            terminal=True,
            explain=(
                "Passes a course question to that course's tutor, which cites "
                "your files and makes quizzes, guides and mind maps."
            ),
        ),
    )
}


def catalog() -> str:
    """One line per tool. Part of the fixed prompt prefix, so a local
    server's prompt cache keeps it between steps and turns."""
    return "\n".join(f"- {tool.usage}: {tool.summary}" for tool in TOOLS.values())
