"""What the assistant knows at the start of a turn, written compactly.

Every turn starts with the same small briefing so most requests need no
tool call at all: the student's notes, their courses (with the next
deadline of each), where the student is in the app, the thread so far, and
today's date. It is ordered from least to most likely to change (notes,
courses, page, chat), so a local server's prompt cache reuses as much of it
as possible between turns.

The page is what makes the assistant work *in* the app: asked from a
source with a paragraph selected, "make flashcards from this" needs no
lookup, because `here` already names that source and its course, and the
selection is in the briefing (inside the fence like any course text, since
it came from a file).
"""

from __future__ import annotations

import logging
import re
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import date, timedelta
from threading import Lock
from uuid import UUID

from src.backend.assistant import repo
from src.backend.assistant.handles import Handles, Passage
from src.backend.assistant.tools import (
    SELECTION_CHARS,
    CourseInfo,
    MaterialInfo,
    snippet,
)
from src.backend.common import (
    artifacts_repo,
    assessments,
    courses_repo,
    provider,
    sources_repo,
)
from src.backend.common.db import connection
from src.backend.common.prompt_registry import (
    grounded_prompt,
    load_prompt,
    strip_fence_echo,
)
from src.backend.common.providers import ProviderChoice
from src.backend.common.queries import get
from src.backend.common.schemas.assessments import UpcomingAssessment

logger = logging.getLogger(__name__)

# The last two exchanges are shown (cut short); earlier ones live in the
# rolling summary, folded three exchanges at a time.
RECENT_MESSAGES = 4
SUMMARY_BATCH_MESSAGES = 6
EXCERPT_CHARS = 360
SUMMARY_MAX_CHARS = 900
# Passages from earlier replies that stay addressable (read p3).
CARRIED_PASSAGES = 12
NEXT_DUE_DAYS = 60
_SUMMARY_LOCK = Lock()
_SUMMARIZING: set[UUID] = set()
_HANDLE_CITE = re.compile(r"\[(?:[cspanm]\d{1,3}(?:\s*,\s*)?)+\]")


def course_refs(handles: Handles) -> list[tuple[str, CourseInfo]]:
    """The courses with handles, in handle order (handles are minted in
    order, so the scan stops at the first gap)."""
    found: list[tuple[str, CourseInfo]] = []
    index = 1
    while (value := handles.get(f"c{index}", "course")) is not None:
        found.append((f"c{index}", value))
        index += 1
    return found


@dataclass(frozen=True)
class Page:
    """Where the student asked from: ids from the page's address, and text
    they had selected. Every id is checked against the others before it is
    used, so a stale or hand-edited address names nothing."""

    course_id: UUID | None = None
    source_id: UUID | None = None
    chunk_id: UUID | None = None
    artifact_id: UUID | None = None
    view: str = ""
    selection: str = ""


@dataclass(frozen=True)
class Place:
    text: str = ""
    selection: str = ""
    label: str = ""


def place(handles: Handles, page: Page | None) -> Place:
    """Name the student's page with handles and point `here` at it."""
    if page is None:
        return Place()
    parts: list[str] = []
    labels: list[str] = []
    course_ref = handles.ref_of("course", page.course_id) if page.course_id else None
    course = handles.get(course_ref, "course") if course_ref else None
    if isinstance(course, CourseInfo) and course_ref:
        handles.set_here("course", course_ref)
        parts.append(f"{course_ref} {course.name}")
        labels.append(course.name)
        if page.source_id is not None:
            source = sources_repo.get_source(course.course_id, page.source_id)
            if source is not None:
                ref = handles.add(
                    "source",
                    source.source_id,
                    (course.course_id, source.source_id, source.filename),
                )
                handles.set_here("source", ref)
                parts.append(f"{ref} {source.filename}")
                labels.append(source.filename)
                if page.chunk_id is not None:
                    _here_passage(
                        handles,
                        course,
                        source.source_id,
                        source.filename,
                        page.chunk_id,
                        parts,
                    )
        if page.artifact_id is not None:
            artifact = artifacts_repo.get_artifact(course.course_id, page.artifact_id)
            if artifact is not None:
                info = MaterialInfo(
                    course.course_id,
                    artifact.artifact_id,
                    artifact.title,
                    artifact.kind,
                )
                ref = handles.add("material", artifact.artifact_id, info)
                handles.set_here("material", ref)
                parts.append(f"{ref} {artifact.title} [{artifact.kind}]")
                labels.append(artifact.title)
        if page.view and page.source_id is None and page.artifact_id is None:
            parts.append(f"its {page.view} page")
    elif page.view:
        parts.append(f"the {page.view} page")
        labels.append(page.view.capitalize())
    selection = (
        snippet(page.selection, SELECTION_CHARS) if page.selection.strip() else ""
    )
    if not parts:
        return Place(selection=selection)
    here = handles.resolve("here")
    text = "The student is looking at: " + " › ".join(parts)
    if here != "here":
        text += f'. "here" means {here}.'
    return Place(text=text, selection=selection, label=" › ".join(labels))


def _here_passage(
    handles: Handles,
    course: CourseInfo,
    source_id: UUID,
    filename: str,
    chunk_id: UUID,
    parts: list[str],
) -> None:
    with connection() as conn:
        row = conn.execute(
            get("assistant", "here_passage"),
            {
                "chunk_id": chunk_id,
                "source_id": source_id,
                "course_id": course.course_id,
            },
        ).fetchone()
    if row is None:
        return
    passage = Passage(
        chunk_id=chunk_id,
        course_id=course.course_id,
        course_name=course.name,
        source_id=source_id,
        filename=filename,
        label=f"passage {int(row['chunk_index']) + 1}",
        text=snippet(row["text"], 400),
    )
    ref = handles.add("passage", chunk_id, passage)
    handles.set_here("passage", ref)
    parts.append(f"{ref} {passage.label}")


@dataclass(frozen=True)
class Briefing:
    """The data block every step of a turn reads."""

    notes: str
    courses: str
    conversation: str
    place: Place = Place()

    def render(self) -> str:
        parts = [
            f"Notes about the student:\n{self.notes}",
            f"Courses:\n{self.courses}",
        ]
        if self.place.text:
            parts.append(self.place.text)
        if self.place.selection:
            parts.append(
                f'Text the student selected on that page:\n"{self.place.selection}"'
            )
        if self.conversation:
            parts.append(self.conversation)
        return "\n\n".join(parts)


def _excerpt(text: str, limit: int = EXCERPT_CHARS) -> str:
    return snippet(_HANDLE_CITE.sub("", text), limit)


def seed_handles(handles: Handles, history: Sequence[repo.ThreadMessage]) -> None:
    """Courses first (c1… in the order the student made them), then the
    passages earlier replies read, under the names those replies used. A
    passage whose course is gone (trashed or deleted) is dropped."""
    live = set()
    for course in courses_repo.list_courses():
        live.add(course.course_id)
        handles.add(
            "course", course.course_id, CourseInfo(course.course_id, course.name)
        )
    carried = 0
    for message in reversed(history):
        if message.role != "assistant":
            continue
        for ref, raw in (message.payload.get("handles") or {}).items():
            if carried >= CARRIED_PASSAGES:
                return
            try:
                passage = Passage.from_json(raw)
            except (KeyError, TypeError, ValueError):
                continue
            if passage.course_id not in live:
                continue
            handles.restore(ref, "passage", passage.chunk_id, passage)
            carried += 1


def _notes_block(handles: Handles) -> str:
    notes = repo.notes()
    if not notes:
        return "(none yet)"
    lines = []
    for note in notes:
        ref = handles.add("note", note.note_id, note)
        course = ""
        if note.course_id is not None:
            course_ref = handles.add(
                "course",
                note.course_id,
                CourseInfo(note.course_id, note.course_name or ""),
            )
            course = f" ({course_ref})"
        lines.append(f"{ref}{course}: {note.text}")
    return "\n".join(lines)


def _courses_block(handles: Handles, today: date) -> str:
    listed = course_refs(handles)
    if not listed:
        return "(no courses yet: the student can create one under My courses)"
    stats = courses_repo.source_stats([info.course_id for _, info in listed])
    with connection() as conn:
        upcoming = assessments.upcoming(
            conn, today, today + timedelta(days=NEXT_DUE_DAYS)
        )
    next_due: dict[UUID, UpcomingAssessment] = {}
    for entry in upcoming:
        next_due.setdefault(entry.course_id, entry)
    lines = []
    for ref, info in listed:
        count = stats.get(info.course_id, (0, 0))[0]
        line = f"{ref} {info.name} · {count} {'source' if count == 1 else 'sources'}"
        item = next_due.get(info.course_id)
        if item is not None and item.due_date is not None:
            days = (item.due_date - today).days
            when = "today" if days == 0 else "tomorrow" if days == 1 else f"in {days}d"
            line += f" · next: {item.title} {when}"
        lines.append(line)
    return "\n".join(lines)


def _turn_text(message: repo.ThreadMessage) -> str:
    text = _excerpt(message.text)
    tutor = message.payload.get("tutor") if message.role == "assistant" else None
    if isinstance(tutor, dict) and tutor.get("course_name"):
        text = f"(the {tutor['course_name']} tutor answered) {text}"
    return text


def _speaker(role: str) -> str:
    return "Student" if role == "user" else "Assistant"


def conversation_block(
    thread: repo.Thread, history: Sequence[repo.ThreadMessage]
) -> str:
    recent = list(history[-RECENT_MESSAGES:])
    waiting = [
        m
        for m in history[-(RECENT_MESSAGES + SUMMARY_BATCH_MESSAGES) : -RECENT_MESSAGES]
        if m.seq > thread.summary_through
    ]
    parts = []
    if thread.summary:
        parts.append(f"Summary of the earlier chat:\n{thread.summary}")
    shown = [*waiting, *recent]
    if shown:
        parts.append(
            "Recent turns:\n"
            + "\n".join(f"{_speaker(m.role)}: {_turn_text(m)}" for m in shown)
        )
    return "\n\n".join(parts)


def briefing(
    handles: Handles,
    thread: repo.Thread,
    history: Sequence[repo.ThreadMessage],
    today: date,
    page: Page | None = None,
) -> Briefing:
    seed_handles(handles, history)
    notes = _notes_block(handles)
    courses = _courses_block(handles, today)
    return Briefing(
        notes=notes,
        courses=courses,
        conversation=conversation_block(thread, history),
        place=place(handles, page),
    )


# --- rolling summary ----------------------------------------------------------


@dataclass(frozen=True)
class PendingSummary:
    previous: str
    transcript: str
    through: int


def pending_summary(
    thread: repo.Thread, history: Sequence[repo.ThreadMessage]
) -> PendingSummary | None:
    older = [m for m in history[:-RECENT_MESSAGES] if m.seq > thread.summary_through]
    if not older or (thread.summary_through and len(older) < SUMMARY_BATCH_MESSAGES):
        return None
    older = older[:SUMMARY_BATCH_MESSAGES]
    return PendingSummary(
        previous=thread.summary,
        transcript="\n".join(f"{_speaker(m.role)}: {_turn_text(m)}" for m in older),
        through=older[-1].seq,
    )


def summarize_pending(thread_id: UUID) -> None:
    """Fold scrolled-out turns into the summary, after the reply is sent. A
    failure only means the next turn tries again."""
    with _SUMMARY_LOCK:
        if thread_id in _SUMMARIZING:
            return
        _SUMMARIZING.add(thread_id)
    try:
        with connection() as conn:
            thread = repo.load_thread(conn, thread_id)
            history = repo.messages(conn, thread_id) if thread else []
        if thread is None:
            return
        pending = pending_summary(thread, history)
        if pending is None:
            return
        choice = (
            ProviderChoice.model_validate(thread.model_choice)
            if thread.model_choice
            else None
        )
        material = (
            f"Current summary:\n{pending.previous or '(none yet)'}\n\n"
            f"New turns:\n{pending.transcript}"
        )
        try:
            result = provider.generate(
                "conversation_summary",
                grounded_prompt(load_prompt("conversation_summary"), material),
                choice=choice,
            )
        except Exception:  # noqa: BLE001 - best effort; retried next turn
            logger.warning("assistant summary failed", exc_info=True)
            return
        summary = snippet(strip_fence_echo(result.text), SUMMARY_MAX_CHARS)
        repo.set_summary(thread_id, summary, pending.through)
    finally:
        with _SUMMARY_LOCK:
            _SUMMARIZING.discard(thread_id)
