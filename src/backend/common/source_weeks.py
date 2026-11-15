"""Which weeks of the course a source belongs to.

Four origins, in precedence order:

- ``user``: weeks set by hand. They replace every inferred week; an empty
  hand-set list means "this source has no week".
- ``canvas``: the week of the Canvas module the instructor put the file or
  page in ("Week 3: Parties"), written by each Canvas sync. It is this
  term's placement, so it outranks a filename reused from an earlier term.
- ``filename``: a week named in the filename ("Week3_Sep9.pdf"). It is an
  explicit statement by whoever named the file, so it outranks inference.
- ``syllabus``: weeks matched from the course outline
  (`syllabus_outline`). Readings rarely carry a week in their filename, so
  without this a week filter found a week's slides and dropped its readings.

A source can belong to several weeks: one reading assigned in two weeks is
one file (uploads are deduplicated by content), so a single filename week
cannot describe it.
"""

from __future__ import annotations

import re
from collections.abc import Collection, Mapping
from dataclasses import dataclass
from typing import Literal
from uuid import UUID

from src.backend.common.db import Connection
from src.backend.common.queries import get

_FILE = "source_weeks"

WeekOrigin = Literal["user", "canvas", "filename", "syllabus"]
MAX_WEEK = 52

_FILENAME_WEEK = re.compile(r"(?i)(?<![a-z])(?:weeks?|wk)[\s_-]*0?(\d{1,2})(?!\d)")


@dataclass(frozen=True)
class SourceWeeks:
    weeks: tuple[int, ...]
    # None when nothing assigns the source a week.
    origin: WeekOrigin | None


NO_WEEKS = SourceWeeks((), None)


def filename_week(filename: str) -> int | None:
    match = _FILENAME_WEEK.search(filename or "")
    if match is None:
        return None
    week = int(match.group(1))
    return week if 1 <= week <= MAX_WEEK else None


def resolve(filename: str, stored: Mapping[str, Collection[int]]) -> SourceWeeks:
    """The weeks that apply to one source, by precedence."""
    if "user" in stored:
        return SourceWeeks(tuple(sorted(w for w in set(stored["user"]) if w)), "user")
    if stored.get("canvas"):
        return SourceWeeks(tuple(sorted(set(stored["canvas"]))), "canvas")
    week = filename_week(filename)
    if week is not None:
        return SourceWeeks((week,), "filename")
    if stored.get("syllabus"):
        return SourceWeeks(tuple(sorted(set(stored["syllabus"]))), "syllabus")
    return NO_WEEKS


def course_weeks(
    conn: Connection, course_id: UUID, *, indexed_only: bool = False
) -> dict[UUID, SourceWeeks]:
    """Each source's weeks. `indexed_only` keeps only sources retrieval can
    search, so a week filter never selects a source with no passages."""
    rows = conn.execute(
        get(_FILE, "course_source_weeks"),
        {"course_id": course_id, "indexed_only": indexed_only},
    ).fetchall()
    filenames: dict[UUID, str] = {}
    stored: dict[UUID, dict[str, set[int]]] = {}
    for row in rows:
        filenames[row["source_id"]] = row["filename"] or ""
        if row["origin"] is not None:
            stored.setdefault(row["source_id"], {}).setdefault(
                row["origin"], set()
            ).add(int(row["week"]))
    return {
        source_id: resolve(filename, stored.get(source_id, {}))
        for source_id, filename in filenames.items()
    }


def user_weeks(conn: Connection, source_id: UUID) -> tuple[int, ...] | None:
    """The hand-set weeks, or None when the user set none (inference
    applies). An explicit "no week" is the empty tuple."""
    rows = conn.execute(
        get(_FILE, "source_user_weeks"), {"source_id": source_id}
    ).fetchall()
    if not rows:
        return None
    return tuple(int(row["week"]) for row in rows if row["week"])


def set_user_weeks(
    conn: Connection, source_id: UUID, weeks: Collection[int] | None
) -> None:
    """Replace the hand-set weeks. None returns the source to inference; an
    empty collection says it has no week. The caller commits."""
    if weeks is not None and any(not 1 <= week <= MAX_WEEK for week in weeks):
        raise ValueError(f"a week must be between 1 and {MAX_WEEK}")
    conn.execute(get(_FILE, "delete_user_weeks"), {"source_id": source_id})
    if weeks is None:
        return
    conn.executemany(
        get(_FILE, "insert_week"),
        [
            {"source_id": source_id, "origin": "user", "week": week}
            for week in (sorted(set(weeks)) or [0])
        ],
    )


def replace_canvas_weeks(
    conn: Connection, course_id: UUID, weeks: Mapping[UUID, Collection[int]]
) -> None:
    """Set the course's Canvas module weeks to exactly `weeks`. The caller
    commits."""
    conn.execute(get(_FILE, "delete_course_canvas_weeks"), {"course_id": course_id})
    conn.executemany(
        get(_FILE, "insert_week"),
        [
            {"source_id": source_id, "origin": "canvas", "week": week}
            for source_id, found in weeks.items()
            for week in sorted(set(found))
            if 1 <= week <= MAX_WEEK
        ],
    )


def refresh_syllabus_weeks(conn: Connection, course_id: UUID) -> int:
    """Recompute the course's syllabus-matched weeks from its indexed
    syllabus text. Returns how many sources were matched. The caller
    commits."""
    from src.backend.common import syllabus_outline

    passages = conn.execute(
        get(_FILE, "syllabus_passages"), {"course_id": course_id}
    ).fetchall()
    syllabus_ids = {row["source_id"] for row in passages}
    entries = syllabus_outline.parse_outline("\n".join(row["text"] for row in passages))
    rows = conn.execute(
        get(_FILE, "course_source_weeks"),
        {"course_id": course_id, "indexed_only": False},
    ).fetchall()
    filenames = {
        row["source_id"]: row["filename"] or ""
        for row in rows
        if row["source_id"] not in syllabus_ids
    }
    matches = syllabus_outline.match_sources(entries, filenames)
    conn.execute(get(_FILE, "delete_course_syllabus_weeks"), {"course_id": course_id})
    conn.executemany(
        get(_FILE, "insert_week"),
        [
            {"source_id": source_id, "origin": "syllabus", "week": week}
            for source_id, weeks in matches.items()
            for week in weeks
        ],
    )
    return len(matches)
