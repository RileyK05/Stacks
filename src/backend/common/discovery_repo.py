"""Read-only discovery: what the library holds, and where a word appears.

Search is deliberately plain: case-insensitive substring matching over the
course names, source filenames, passages inside indexed files, chat titles
and messages, artifact titles and typed content, assessment titles, assistant
threads and notes. It reads the same local tables every other endpoint reads,
returns where each hit lives, and never asks a model to decide relevance.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime
from typing import Any, Literal
from uuid import UUID

from src.backend.common.db import Connection
from src.backend.common.queries import get

_FILE = "discovery"

SearchKind = Literal[
    "course",
    "source",
    "passage",
    "chat",
    "artifact",
    "assessment",
    "assistant",
    "note",
]

_SNIPPET_CHARS = 190
_SEARCH_ORDER = {
    kind: position
    for position, kind in enumerate(
        (
            "passage",
            "chat",
            "artifact",
            "source",
            "assessment",
            "course",
            "assistant",
            "note",
        )
    )
}


@dataclass(frozen=True)
class SearchHit:
    kind: SearchKind
    target_id: str
    title: str
    snippet: str | None = None
    course_id: UUID | None = None
    course_name: str | None = None
    source_id: UUID | None = None
    updated_at: datetime | None = None


def _timestamp(value: Any) -> datetime | None:
    """Aggregate subqueries come back as text, real columns as datetimes."""
    if value is None:
        return None
    if isinstance(value, datetime):
        return value
    try:
        return datetime.fromisoformat(str(value))
    except ValueError:
        return None


def _text(value: Any) -> str:
    return " ".join(str(value).split())


def _short(text: str, length: int) -> str:
    text = _text(text)
    if len(text) <= length:
        return text
    cut = text[:length].rsplit(" ", 1)[0]
    return f"{cut}…"


def _snippet(text: Any, query: str) -> str | None:
    cleaned = _text(text)
    if not cleaned:
        return None
    position = cleaned.lower().find(query.lower())
    if position < 0:
        return _short(cleaned, _SNIPPET_CHARS)
    start = max(0, position - 70)
    end = min(len(cleaned), start + _SNIPPET_CHARS)
    prefix = "…" if start > 0 else ""
    suffix = "…" if end < len(cleaned) else ""
    return f"{prefix}{cleaned[start:end]}{suffix}"


def _strings(value: Any) -> list[str]:
    """Flatten an artifact's typed JSON into the text a person wrote."""
    found: list[str] = []

    def walk(item: Any) -> None:
        if isinstance(item, str):
            if item.strip():
                found.append(item)
        elif isinstance(item, dict):
            for nested in item.values():
                walk(nested)
        elif isinstance(item, list):
            for nested in item:
                walk(nested)

    walk(value)
    return found


def counts(conn: Connection) -> dict[str, int]:
    row = conn.execute(get(_FILE, "library_counts")).fetchone()
    return {name: int(row[name]) for name in row}


def courses(conn: Connection, today: date) -> list[dict[str, Any]]:
    rows = conn.execute(
        get(_FILE, "library_courses"), {"today": today.isoformat()}
    ).fetchall()
    result: list[dict[str, Any]] = []
    for row in rows:
        created = _timestamp(row["created_at"])
        moments = [
            moment
            for moment in (
                created,
                _timestamp(row["last_chat_at"]),
                _timestamp(row["last_artifact_at"]),
            )
            if moment is not None
        ]
        result.append(
            {
                "course_id": row["course_id"],
                "name": row["name"],
                "created_at": created,
                "source_count": int(row["source_count"]),
                "indexed_source_count": int(row["indexed_source_count"]),
                "artifact_count": int(row["artifact_count"]),
                "chat_count": int(row["chat_count"]),
                "last_activity_at": max(moments) if moments else created,
                "next_due": (
                    date.fromisoformat(row["next_due"])
                    if row["next_due"] is not None
                    else None
                ),
            }
        )
    return result


def recent_chats(conn: Connection, limit: int = 6) -> list[dict[str, Any]]:
    rows = conn.execute(get(_FILE, "recent_chats"), {"limit": limit}).fetchall()
    return [
        {
            "conversation_id": str(row["conversation_id"]),
            "title": row["title"],
            "course_id": row["course_id"],
            "course_name": row["course_name"],
            "message_count": int(row["message_count"]),
            "updated_at": _timestamp(row["updated_at"]),
        }
        for row in rows
    ]


def recent_artifacts(conn: Connection, limit: int = 6) -> list[dict[str, Any]]:
    rows = conn.execute(get(_FILE, "recent_artifacts"), {"limit": limit}).fetchall()
    return [
        {
            "artifact_id": row["artifact_id"],
            "title": row["title"],
            "kind": row["kind"],
            "course_id": row["course_id"],
            "course_name": row["course_name"],
            "updated_at": _timestamp(row["updated_at"]),
        }
        for row in rows
    ]


def recent_threads(conn: Connection, limit: int = 5) -> list[dict[str, Any]]:
    rows = conn.execute(get(_FILE, "recent_threads"), {"limit": limit}).fetchall()
    return [
        {
            "thread_id": str(row["thread_id"]),
            "title": row["title"],
            "message_count": int(row["message_count"]),
            "updated_at": _timestamp(row["updated_at"]),
        }
        for row in rows
    ]


def search(conn: Connection, query: str, limit: int = 8) -> list[SearchHit]:
    if not query.strip():
        return []
    params = {"q": query, "limit": limit}
    hits: list[SearchHit] = []

    for row in conn.execute(get(_FILE, "search_passages"), params).fetchall():
        hits.append(
            SearchHit(
                kind="passage",
                target_id=str(row["chunk_id"]),
                title=row["filename"],
                snippet=_snippet(row["text"], query),
                course_id=row["course_id"],
                course_name=row["course_name"],
                source_id=row["source_id"],
                updated_at=_timestamp(row["updated_at"]),
            )
        )

    for row in conn.execute(get(_FILE, "search_courses"), params).fetchall():
        hits.append(
            SearchHit(
                kind="course",
                target_id=str(row["course_id"]),
                title=row["name"],
                snippet="Course library",
                updated_at=_timestamp(row["updated_at"]),
            )
        )

    for row in conn.execute(get(_FILE, "search_sources"), params).fetchall():
        kind = str(row["source_type"]).replace("_", " ").title()
        hits.append(
            SearchHit(
                kind="source",
                target_id=str(row["source_id"]),
                title=row["filename"],
                snippet=f"{kind} · {str(row['status']).title()}",
                course_id=row["course_id"],
                course_name=row["course_name"],
                source_id=row["source_id"],
                updated_at=_timestamp(row["updated_at"]),
            )
        )

    for row in conn.execute(get(_FILE, "search_chats"), params).fetchall():
        title = row["title"] or "New chat"
        matched = row["matched_text"]
        hits.append(
            SearchHit(
                kind="chat",
                target_id=str(row["conversation_id"]),
                title=_short(title, 100),
                snippet=_snippet(matched, query) if matched else None,
                course_id=row["course_id"],
                course_name=row["course_name"],
                updated_at=_timestamp(row["updated_at"]),
            )
        )

    for row in conn.execute(get(_FILE, "search_artifacts"), params).fetchall():
        body = " ".join(_strings(row["content"]))
        if query.lower() in str(row["title"]).lower():
            snippet = _short(body, _SNIPPET_CHARS) if body else None
        else:
            snippet = _snippet(body, query)
        hits.append(
            SearchHit(
                kind="artifact",
                target_id=str(row["artifact_id"]),
                title=row["title"],
                snippet=snippet,
                course_id=row["course_id"],
                course_name=row["course_name"],
                updated_at=_timestamp(row["updated_at"]),
            )
        )

    for row in conn.execute(get(_FILE, "search_assessments"), params).fetchall():
        detail = str(row["kind"]).replace("_", " ").title()
        snippet = f"{detail} · due {row['due_date']}" if row["due_date"] else detail
        hits.append(
            SearchHit(
                kind="assessment",
                target_id=str(row["assessment_id"]),
                title=row["title"],
                snippet=snippet,
                course_id=row["course_id"],
                course_name=row["course_name"],
                updated_at=_timestamp(row["updated_at"]),
            )
        )

    for row in conn.execute(get(_FILE, "search_assistant_threads"), params).fetchall():
        matched = row["matched_text"]
        hits.append(
            SearchHit(
                kind="assistant",
                target_id=str(row["thread_id"]),
                title=row["title"] or "New chat",
                snippet=_snippet(matched, query) if matched else None,
                updated_at=_timestamp(row["updated_at"]),
            )
        )

    for row in conn.execute(get(_FILE, "search_notes"), params).fetchall():
        text = _text(row["text"])
        hits.append(
            SearchHit(
                kind="note",
                target_id=str(row["note_id"]),
                title=_short(text, 100),
                snippet=_snippet(text, query),
                course_id=row["course_id"],
                course_name=row["course_name"],
                updated_at=_timestamp(row["updated_at"]),
            )
        )

    return sorted(hits, key=lambda hit: _SEARCH_ORDER[hit.kind])
