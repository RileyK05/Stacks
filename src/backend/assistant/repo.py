"""The study assistant's storage (migration 028): threads, their messages,
the notes it keeps about the student, and the course chats it hands course
questions to."""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any, Literal
from uuid import UUID, uuid4

from src.backend.common.conversations_repo import title_from
from src.backend.common.db import Connection, connection
from src.backend.common.queries import get

_FILE = "assistant"
NOTE_MAX_LENGTH = 240
# Every note is in every prompt, so the notebook is small on purpose: the
# oldest assistant-written note gives way to a new one past this.
MAX_NOTES = 30


@dataclass(frozen=True)
class Thread:
    thread_id: UUID
    title: str
    model_choice: dict[str, Any] | None
    created_at: datetime
    updated_at: datetime
    message_count: int
    summary: str = ""
    summary_through: int = 0


@dataclass(frozen=True)
class ThreadMessage:
    message_id: UUID
    thread_id: UUID
    seq: int
    role: str
    text: str
    created_at: datetime
    payload: dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class Note:
    note_id: UUID
    text: str
    course_id: UUID | None
    course_name: str | None
    origin: Literal["assistant", "student"]
    created_at: datetime


def _thread(row: dict[str, Any]) -> Thread:
    return Thread(
        thread_id=row["thread_id"],
        title=row["title"],
        model_choice=row["model_choice"],
        created_at=row["created_at"],
        updated_at=row["updated_at"],
        message_count=row["message_count"],
        summary=row.get("summary", ""),
        summary_through=row.get("summary_through", 0),
    )


def _message(row: dict[str, Any]) -> ThreadMessage:
    return ThreadMessage(
        message_id=row["message_id"],
        thread_id=row["thread_id"],
        seq=row["seq"],
        role=row["role"],
        text=row["text"],
        created_at=row["created_at"],
        payload=row["payload"] if isinstance(row["payload"], dict) else {},
    )


def _note(row: dict[str, Any]) -> Note:
    return Note(
        note_id=row["note_id"],
        text=row["text"],
        course_id=row["course_id"],
        course_name=row["course_name"],
        origin=row["origin"],
        created_at=row["created_at"],
    )


# --- threads ------------------------------------------------------------


def list_threads() -> list[Thread]:
    with connection() as conn:
        return [_thread(row) for row in conn.execute(get(_FILE, "list_threads"))]


def load_thread(conn: Connection, thread_id: UUID) -> Thread | None:
    row = conn.execute(get(_FILE, "get_thread"), {"thread_id": thread_id}).fetchone()
    return _thread(row) if row else None


def get_thread(thread_id: UUID) -> Thread | None:
    with connection() as conn:
        return load_thread(conn, thread_id)


def create_thread(title: str = "") -> Thread:
    thread_id = uuid4()
    with connection() as conn:
        conn.execute(
            get(_FILE, "create_thread"), {"thread_id": thread_id, "title": title}
        )
        conn.commit()
        thread = load_thread(conn, thread_id)
    assert thread is not None
    return thread


def update_thread(
    thread_id: UUID, *, title: str, model_choice: dict[str, Any] | None
) -> Thread | None:
    with connection() as conn:
        conn.execute(
            get(_FILE, "update_thread"),
            {
                "thread_id": thread_id,
                "title": title,
                "model_choice": (
                    json.dumps(model_choice) if model_choice is not None else None
                ),
            },
        )
        conn.commit()
        return load_thread(conn, thread_id)


def delete_thread(thread_id: UUID) -> bool:
    with connection() as conn:
        deleted = conn.execute(
            get(_FILE, "delete_thread"), {"thread_id": thread_id}
        ).rowcount
        conn.commit()
    return bool(deleted)


def messages(conn: Connection, thread_id: UUID) -> list[ThreadMessage]:
    rows = conn.execute(get(_FILE, "messages"), {"thread_id": thread_id})
    return [_message(row) for row in rows]


def get_message(
    conn: Connection, thread_id: UUID, message_id: UUID
) -> ThreadMessage | None:
    row = conn.execute(
        get(_FILE, "get_message"), {"thread_id": thread_id, "message_id": message_id}
    ).fetchone()
    return _message(row) if row else None


def set_payload(conn: Connection, message_id: UUID, payload: dict[str, Any]) -> None:
    """Replace a message's payload (an approval card changed). Part of the
    caller's transaction."""
    conn.execute(
        get(_FILE, "set_payload"),
        {"message_id": message_id, "payload": json.dumps(payload, ensure_ascii=False)},
    )


def add_turn(
    conn: Connection,
    thread_id: UUID,
    *,
    question: str,
    answer: str,
    payload: dict[str, Any],
    question_payload: dict[str, Any] | None = None,
) -> tuple[ThreadMessage, ThreadMessage]:
    """Record one question and its reply and title an untitled thread from
    its first question. Part of the caller's transaction."""
    if not conn.in_transaction:
        conn.execute("BEGIN IMMEDIATE")
    seq = int(
        conn.execute(get(_FILE, "next_seq"), {"thread_id": thread_id}).fetchone()["seq"]
    )
    stored = []
    for offset, role, text, data in (
        (0, "user", question, question_payload or {}),
        (1, "assistant", answer, payload),
    ):
        row = conn.execute(
            get(_FILE, "add_message"),
            {
                "message_id": uuid4(),
                "thread_id": thread_id,
                "seq": seq + offset,
                "role": role,
                "text": text,
                "payload": json.dumps(data, ensure_ascii=False),
            },
        ).fetchone()
        if row is None:
            raise RuntimeError("message insert did not return a row")
        stored.append(_message(row))
    conn.execute(
        get(_FILE, "set_title_if_empty"),
        {"thread_id": thread_id, "title": title_from(question)},
    )
    conn.execute(get(_FILE, "touch_thread"), {"thread_id": thread_id})
    return stored[0], stored[1]


def set_summary(thread_id: UUID, summary: str, through: int) -> None:
    """Store a newer rolling summary; an older one never overwrites it."""
    if not summary.strip():
        return
    with connection() as conn:
        conn.execute(
            get(_FILE, "set_summary"),
            {"thread_id": thread_id, "summary": summary, "summary_through": through},
        )
        conn.commit()


# --- notes --------------------------------------------------------------


def notes(conn: Connection | None = None) -> list[Note]:
    if conn is not None:
        return [_note(row) for row in conn.execute(get(_FILE, "notes"))]
    with connection() as own:
        return [_note(row) for row in own.execute(get(_FILE, "notes"))]


def _clean_note(text: str) -> str:
    cleaned = " ".join(text.split())
    if not cleaned:
        raise ValueError("a note needs some text")
    if len(cleaned) > NOTE_MAX_LENGTH:
        cleaned = cleaned[: NOTE_MAX_LENGTH - 1].rsplit(" ", 1)[0] + "…"
    return cleaned


def add_note(
    text: str,
    *,
    course_id: UUID | None = None,
    origin: Literal["assistant", "student"] = "assistant",
) -> Note:
    """Keep a note. The same text twice is kept once; past MAX_NOTES the
    oldest note the assistant wrote makes room (the student's own are never
    dropped)."""
    cleaned = _clean_note(text)
    with connection() as conn:
        conn.execute("BEGIN IMMEDIATE")
        current = notes(conn)
        for existing in current:
            if (
                existing.text.casefold() == cleaned.casefold()
                and existing.course_id == course_id
            ):
                conn.rollback()
                return existing
        if len(current) >= MAX_NOTES:
            oldest = next((n for n in current if n.origin == "assistant"), None)
            if oldest is None:
                conn.rollback()
                raise ValueError(
                    "the notebook is full; delete a note before adding another"
                )
            conn.execute(get(_FILE, "delete_note"), {"note_id": oldest.note_id})
        note_id = uuid4()
        conn.execute(
            get(_FILE, "add_note"),
            {
                "note_id": note_id,
                "text": cleaned,
                "course_id": course_id,
                "origin": origin,
            },
        )
        conn.commit()
        return next(n for n in notes(conn) if n.note_id == note_id)


def update_note(note_id: UUID, text: str) -> Note | None:
    cleaned = _clean_note(text)
    with connection() as conn:
        changed = conn.execute(
            get(_FILE, "update_note"), {"note_id": note_id, "text": cleaned}
        ).rowcount
        conn.commit()
        if not changed:
            return None
        return next((n for n in notes(conn) if n.note_id == note_id), None)


def delete_note(note_id: UUID) -> bool:
    with connection() as conn:
        deleted = conn.execute(get(_FILE, "delete_note"), {"note_id": note_id}).rowcount
        conn.commit()
    return bool(deleted)


# --- course chats ---------------------------------------------------------


def course_chat(thread_id: UUID, course_id: UUID) -> UUID | None:
    with connection() as conn:
        row = conn.execute(
            get(_FILE, "course_chat"), {"thread_id": thread_id, "course_id": course_id}
        ).fetchone()
    return row["conversation_id"] if row else None


def link_course_chat(thread_id: UUID, course_id: UUID, conversation_id: UUID) -> None:
    with connection() as conn:
        conn.execute(
            get(_FILE, "link_course_chat"),
            {
                "thread_id": thread_id,
                "course_id": course_id,
                "conversation_id": conversation_id,
            },
        )
        conn.commit()
