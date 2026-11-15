"""A course's assessments: stored, derived from the syllabus or Canvas, graded.

Three origins, in precedence order (as for source weeks, `source_weeks`):

- ``user``: added by hand, or a derived row whose definition (title, kind,
  date, time, weight) was edited or that was dismissed. Neither a refresh
  nor a sync changes it, and its kept syllabus key or Canvas id stops them
  from adding it again.
- ``canvas``: follows a Canvas assignment (`canvas_id`) on each sync
  (`canvas.sync`). A syllabus row that names the same assessment is taken
  over rather than duplicated, and a syllabus line Canvas covers (by
  assignment or by assignment group) is not derived at all: when both
  speak, the gradebook is the more exact.
- ``syllabus``: read from the syllabus text (`syllabus_assessments`) and
  rewritten on every refresh, matched by `syllabus_key`.

The done state is the student's in every origin. A grade is too, except
that a grade Canvas entered (`grade_origin`) follows the gradebook: a
regrade arrives, and a typed grade is never overwritten.
"""

from __future__ import annotations

import json
import logging
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, date, datetime
from typing import Any
from uuid import UUID, uuid4

from src.backend.common import syllabus_assessments
from src.backend.common.db import Connection
from src.backend.common.queries import get
from src.backend.common.schemas.assessments import (
    ArchivedAssessment,
    Assessment,
    AssessmentCreate,
    AssessmentEvidence,
    AssessmentKind,
    AssessmentUpdate,
    Standing,
    UpcomingAssessment,
)

logger = logging.getLogger(__name__)

_FILE = "assessments"
_DEFINITION = ("title", "kind", "due_date", "due_time", "weight")
_PROGRESS = ("grade", "status")
_ARCHIVED = (
    "syllabus_key",
    "title",
    "kind",
    "due_date",
    "due_time",
    "weight",
    "grade",
    "status",
)


def _evidence(raw: str | None) -> list[AssessmentEvidence]:
    try:
        items = json.loads(raw or "[]")
    except ValueError:
        return []
    return [AssessmentEvidence.model_validate(item) for item in items]


def _fields(row: Mapping[str, Any]) -> dict[str, Any]:
    return {
        "assessment_id": row["assessment_id"],
        "course_id": row["course_id"],
        "origin": row["origin"],
        "from_syllabus": row["syllabus_key"] is not None,
        "from_canvas": row["canvas_id"] is not None,
        "canvas_group": row["canvas_group"],
        "title": row["title"],
        "kind": row["kind"],
        "due_date": date.fromisoformat(row["due_date"]) if row["due_date"] else None,
        "due_time": row["due_time"],
        "weight": row["weight"],
        "grade": row["grade"],
        "grade_from_canvas": row["grade_origin"] == "canvas",
        "status": row["status"],
        "evidence": _evidence(row["evidence"]),
        "updated_at": row["updated_at"],
    }


def _insert(conn: Connection, **values: Any) -> UUID:
    """Insert one row; the columns not given are empty."""
    assessment_id: UUID = values.pop("assessment_id", None) or uuid4()
    row: dict[str, Any] = {
        "syllabus_key": None,
        "canvas_id": None,
        "canvas_group": None,
        "canvas_definition": None,
        "due_date": None,
        "due_time": None,
        "weight": None,
        "grade": None,
        "status": "open",
        "evidence": "[]",
        **values,
    }
    row.setdefault("grade_origin", "user" if row["grade"] is not None else None)
    conn.execute(
        get(_FILE, "insert_assessment"), {**row, "assessment_id": assessment_id}
    )
    return assessment_id


def list_assessments(conn: Connection, course_id: UUID) -> list[Assessment]:
    rows = conn.execute(
        get(_FILE, "course_assessments"), {"course_id": course_id}
    ).fetchall()
    return [Assessment.model_validate(_fields(row)) for row in rows]


def get_assessment(
    conn: Connection, course_id: UUID, assessment_id: UUID
) -> Assessment | None:
    row = conn.execute(
        get(_FILE, "get_assessment"),
        {"course_id": course_id, "assessment_id": assessment_id},
    ).fetchone()
    return Assessment.model_validate(_fields(row)) if row is not None else None


def create_assessment(
    conn: Connection, course_id: UUID, payload: AssessmentCreate
) -> Assessment:
    """Add one by hand. The caller commits."""
    assessment_id = _insert(
        conn,
        course_id=course_id,
        origin="user",
        title=payload.title.strip(),
        kind=payload.kind,
        due_date=payload.due_date.isoformat() if payload.due_date else None,
        due_time=payload.due_time,
        weight=payload.weight,
        grade=payload.grade,
        status=payload.status,
    )
    created = get_assessment(conn, course_id, assessment_id)
    assert created is not None
    return created


def update_assessment(
    conn: Connection, course_id: UUID, assessment_id: UUID, changes: AssessmentUpdate
) -> Assessment | None:
    """Apply the fields that were sent. A definition change makes the row
    hand-set; a grade or done state does not, though a typed grade stops
    Canvas from updating that grade. The caller commits."""
    current = get_assessment(conn, course_id, assessment_id)
    if current is None:
        return None
    sent = changes.model_fields_set
    params = {"course_id": course_id, "assessment_id": assessment_id}
    definition = {name: getattr(current, name) for name in _DEFINITION}
    for name in _DEFINITION:
        if name in sent:
            definition[name] = getattr(changes, name)
    if definition["title"] is None or definition["kind"] is None:
        raise ValueError("an assessment needs a title and a kind")
    definition["title"] = definition["title"].strip()
    if any(definition[name] != getattr(current, name) for name in _DEFINITION):
        due = definition["due_date"]
        conn.execute(
            get(_FILE, "update_definition"),
            {**params, **definition, "due_date": due.isoformat() if due else None},
        )
    progress = {name: getattr(current, name) for name in _PROGRESS}
    for name in _PROGRESS:
        if name in sent:
            progress[name] = getattr(changes, name)
    if progress["status"] is None:
        progress["status"] = "open"
    if current.status == "dismissed" and "status" not in sent:
        progress["status"] = "dismissed"
    if any(progress[name] != getattr(current, name) for name in _PROGRESS):
        typed = progress["grade"] != current.grade
        grade_origin = "canvas" if current.grade_from_canvas and not typed else "user"
        conn.execute(
            get(_FILE, "update_progress"),
            {
                **params,
                **progress,
                "grade_origin": grade_origin if progress["grade"] is not None else None,
            },
        )
    return get_assessment(conn, course_id, assessment_id)


def remove_assessment(conn: Connection, course_id: UUID, assessment_id: UUID) -> bool:
    """Delete a hand-added assessment; dismiss one the syllabus or Canvas
    lists, so the next refresh or sync does not add it back. The caller
    commits."""
    current = get_assessment(conn, course_id, assessment_id)
    if current is None:
        return False
    params = {"course_id": course_id, "assessment_id": assessment_id}
    if current.from_syllabus or current.from_canvas:
        conn.execute(get(_FILE, "dismiss_assessment"), params)
    else:
        conn.execute(get(_FILE, "delete_assessment"), params)
    return True


def use_syllabus_again(
    conn: Connection, course_id: UUID, assessment_id: UUID
) -> Assessment | None:
    """Return a hand-edited or dismissed syllabus row to the syllabus. None
    when the row is unknown, was never from the syllabus, is Canvas's, or
    the syllabus no longer lists it. The caller commits."""
    current = get_assessment(conn, course_id, assessment_id)
    if current is None or not current.from_syllabus or current.from_canvas:
        return None
    conn.execute(
        get(_FILE, "return_to_syllabus"),
        {"course_id": course_id, "assessment_id": assessment_id},
    )
    refresh_syllabus_assessments(conn, course_id)
    return get_assessment(conn, course_id, assessment_id)


def _uploaded(value: Any) -> date:
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, str):
        try:
            return datetime.fromisoformat(value.replace("Z", "+00:00")).date()
        except ValueError:
            pass
    return datetime.now(UTC).date()


def derived_assessments(
    conn: Connection, course_id: UUID
) -> list[syllabus_assessments.DerivedAssessment]:
    rows = conn.execute(
        get(_FILE, "syllabus_passages"), {"course_id": course_id}
    ).fetchall()
    if not rows:
        return []
    passages = [
        syllabus_assessments.Passage(
            row["source_id"], row["label"] or "", row["text"] or ""
        )
        for row in rows
    ]
    term = syllabus_assessments.infer_term(
        [passage.text for passage in passages[:3]],
        list(dict.fromkeys(row["filename"] or "" for row in rows)),
        _uploaded(rows[0]["source_created_at"]),
    )
    return syllabus_assessments.derive(passages, term)


def _canvas_coverage(
    conn: Connection, course_id: UUID
) -> tuple[dict[str, AssessmentKind], dict[str, AssessmentKind]]:
    """The keys of the course's Canvas assignments and of their groups."""
    titles: dict[str, AssessmentKind] = {}
    groups: dict[str, AssessmentKind] = {}
    for row in conn.execute(
        get(_FILE, "canvas_coverage"), {"course_id": course_id}
    ).fetchall():
        titles[syllabus_assessments.key_of(row["title"])] = row["kind"]
        group = row["canvas_group"] or ""
        if syllabus_assessments.key_of(group):
            groups[syllabus_assessments.key_of(group)] = syllabus_assessments.kind_of(
                group
            )
    return titles, groups


def refresh_syllabus_assessments(conn: Connection, course_id: UUID) -> int:
    """Rewrite the syllabus-derived rows from the course's syllabus text:
    new ones are added, changed ones rewritten, ones it no longer lists
    removed. Hand-set, dismissed and Canvas rows are kept, and a line a
    Canvas assignment or assignment group covers ("Lecture Attendance" and
    the group "Attendance") is left to Canvas. Returns how many the
    syllabus lists. The caller commits."""
    titles, groups = _canvas_coverage(conn, course_id)
    derived = [
        item
        for item in derived_assessments(conn, course_id)
        if not syllabus_assessments.related_keys(titles, item.key, item.kind)
        and not syllabus_assessments.related_keys(groups, item.key, item.kind)
    ]
    existing = {
        row["syllabus_key"]: row["origin"]
        for row in conn.execute(
            get(_FILE, "syllabus_rows"), {"course_id": course_id}
        ).fetchall()
    }
    for item in derived:
        values = {
            "course_id": course_id,
            "syllabus_key": item.key,
            "title": item.title,
            "kind": item.kind,
            "due_date": item.due_date.isoformat() if item.due_date else None,
            "due_time": item.due_time,
            "weight": item.weight,
            "evidence": json.dumps(
                [
                    {"source_id": str(e.source_id), "label": e.label, "text": e.text}
                    for e in item.evidence
                ]
            ),
        }
        if item.key not in existing:
            _insert(conn, **values, origin="syllabus")
        elif existing[item.key] == "syllabus":
            conn.execute(get(_FILE, "rewrite_syllabus_row"), values)
    conn.execute(
        get(_FILE, "delete_stale_syllabus_rows"),
        {"course_id": course_id, "keys": json.dumps([item.key for item in derived])},
    )
    return len(derived)


@dataclass(frozen=True)
class CanvasAssignment:
    """One Canvas assignment as a sync read it (`canvas.sync`)."""

    canvas_id: int
    title: str
    kind: AssessmentKind
    group: str | None
    due_date: date | None
    due_time: str | None
    weight: float | None
    # Percent of the points, when Canvas shows this student a score.
    grade: float | None
    # Submitted, graded or excused.
    done: bool

    def definition(self) -> dict[str, Any]:
        return {
            "title": self.title,
            "kind": self.kind,
            "due_date": self.due_date.isoformat() if self.due_date else None,
            "due_time": self.due_time,
            "weight": self.weight,
        }


def _adoptable(
    rows: Iterable[Mapping[str, Any]], item: CanvasAssignment
) -> Mapping[str, Any] | None:
    """The one unlinked syllabus row that names this assignment."""
    free = {
        row["syllabus_key"]: row
        for row in rows
        if row["canvas_id"] is None and row["syllabus_key"] is not None
    }
    near = syllabus_assessments.related_keys(
        {key: row["kind"] for key, row in free.items()},
        syllabus_assessments.key_of(item.title),
        item.kind,
    )
    return free[near[0]] if len(near) == 1 else None


def apply_canvas(
    conn: Connection, course_id: UUID, items: Sequence[CanvasAssignment]
) -> int:
    """Bring the course's Canvas rows in step with its Canvas assignments.

    A new assignment takes over the syllabus row that names it (keeping
    that row's id, progress and evidence) or is added. A row still
    Canvas's is rewritten; a hand-edited one keeps its definition. Work
    Canvas shows submitted is marked done, and Canvas's grade replaces any
    grade but one the student typed. An assignment Canvas no longer lists
    is removed, or kept as the student's when it carries their progress or
    edits. Returns how many assignments Canvas lists. The caller commits.
    """
    rows = {
        row["assessment_id"]: row
        for row in conn.execute(
            get(_FILE, "canvas_candidates"), {"course_id": course_id}
        ).fetchall()
    }
    by_canvas = {
        row["canvas_id"]: row for row in rows.values() if row["canvas_id"] is not None
    }
    seen: set[int] = set()
    for item in items:
        if item.canvas_id in seen:
            continue
        seen.add(item.canvas_id)
        definition = item.definition()
        canvas = {
            "canvas_id": item.canvas_id,
            "canvas_group": item.group,
            "canvas_definition": json.dumps(definition),
        }
        row = by_canvas.get(item.canvas_id) or _adoptable(rows.values(), item)
        if row is None:
            _insert(
                conn,
                course_id=course_id,
                origin="canvas",
                **canvas,
                **definition,
                grade=item.grade,
                grade_origin="canvas" if item.grade is not None else None,
                status="done" if item.done else "open",
            )
            continue
        # Taken: no later assignment can adopt the same row.
        rows.pop(row["assessment_id"], None)
        params = {"course_id": course_id, "assessment_id": row["assessment_id"]}
        conn.execute(get(_FILE, "link_canvas"), {**params, **canvas})
        conn.execute(get(_FILE, "rewrite_canvas_row"), {**params, **definition})
        grade, grade_origin = row["grade"], row["grade_origin"]
        if item.grade is not None and (grade is None or grade_origin == "canvas"):
            grade, grade_origin = item.grade, "canvas"
        status = "done" if item.done and row["status"] == "open" else row["status"]
        if (grade, status) != (row["grade"], row["status"]):
            conn.execute(
                get(_FILE, "update_progress"),
                {
                    **params,
                    "grade": grade,
                    "grade_origin": grade_origin,
                    "status": status,
                },
            )
    for canvas_id, row in by_canvas.items():
        if canvas_id in seen:
            continue
        untouched = (
            row["origin"] == "canvas"
            and (row["grade"] is None or row["grade_origin"] == "canvas")
            and row["status"] == "open"
        )
        conn.execute(
            get(_FILE, "delete_canvas_row" if untouched else "unlink_canvas_row"),
            {"course_id": course_id, "assessment_id": row["assessment_id"]},
        )
    return len(seen)


def use_canvas_again(
    conn: Connection, course_id: UUID, assessment_id: UUID
) -> Assessment | None:
    """Return a hand-edited or dismissed Canvas row to what Canvas last
    reported, without a network call. None when the row is unknown or no
    Canvas assignment backs it. The caller commits."""
    row = conn.execute(
        get(_FILE, "get_assessment"),
        {"course_id": course_id, "assessment_id": assessment_id},
    ).fetchone()
    if row is None or row["canvas_id"] is None or not row["canvas_definition"]:
        return None
    conn.execute(
        get(_FILE, "return_to_canvas"),
        {
            "course_id": course_id,
            "assessment_id": assessment_id,
            **json.loads(row["canvas_definition"]),
        },
    )
    return get_assessment(conn, course_id, assessment_id)


def standing(assessments: Iterable[Assessment]) -> Standing:
    """The grade so far. Only weighted, graded, undismissed work counts
    toward the average; nothing is assumed about work not yet graded."""
    live = [item for item in assessments if item.status != "dismissed"]
    total = sum(item.weight or 0 for item in live)
    graded = [item for item in live if item.weight and item.grade is not None]
    graded_weight = sum(item.weight or 0 for item in graded)
    earned = sum((item.weight or 0) * (item.grade or 0) / 100 for item in graded)
    return Standing(
        total_weight=round(total, 4),
        graded_weight=round(graded_weight, 4),
        earned=round(earned, 4),
        current_percent=round(earned / graded_weight * 100, 2)
        if graded_weight
        else None,
    )


def upcoming(conn: Connection, start: date, end: date) -> list[UpcomingAssessment]:
    """Open, dated assessments across every live course in [start, end]."""
    rows = conn.execute(
        get(_FILE, "upcoming"), {"start": start.isoformat(), "end": end.isoformat()}
    ).fetchall()
    return [
        UpcomingAssessment.model_validate(
            {**_fields(row), "course_name": row["course_name"]}
        )
        for row in rows
    ]


def export_assessments(conn: Connection, course_id: UUID) -> list[ArchivedAssessment]:
    """Hand-set and Canvas rows, and syllabus rows that carry the student's
    progress. A Canvas row travels as the student's own: the importing app
    is not linked to Canvas."""
    return [
        ArchivedAssessment.model_validate(
            {
                **{name: row[name] for name in _ARCHIVED},
                "origin": "syllabus" if row["origin"] == "syllabus" else "user",
                "evidence": _evidence(row["evidence"]),
            }
        )
        for row in conn.execute(
            get(_FILE, "archive_rows"), {"course_id": course_id}
        ).fetchall()
    ]


def import_assessments(
    conn: Connection,
    course_id: UUID,
    items: Iterable[ArchivedAssessment],
    source_map: Mapping[UUID, UUID],
) -> None:
    """Recreate exported assessments in a new course. Evidence follows its
    source to the new course's copy; evidence from a source that did not
    travel is dropped. The caller commits."""
    for item in items:
        evidence = [
            {
                "source_id": str(source_map[entry.source_id]),
                "label": entry.label,
                "text": entry.text,
            }
            for entry in item.evidence
            if entry.source_id in source_map
        ]
        _insert(
            conn,
            course_id=course_id,
            origin=item.origin if item.syllabus_key else "user",
            syllabus_key=item.syllabus_key,
            title=item.title,
            kind=item.kind,
            due_date=item.due_date.isoformat() if item.due_date else None,
            due_time=item.due_time,
            weight=item.weight,
            grade=item.grade,
            status=item.status,
            evidence=json.dumps(evidence),
        )
