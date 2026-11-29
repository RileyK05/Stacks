"""Bring one linked course in step with its Canvas course.

What a sync takes, and where it goes:

- files (the course's Files, or the files its modules link when the Files
  page is hidden from students) become sources, through the same upload
  path as a picked file: deduplicated by content, sniffed for type, queued
  for indexing;
- module pages become Markdown sources, and the syllabus page a syllabus
  source, so the outline and assessment readers see it like a PDF;
- a module named for a week ("Week 3: Parties") places its files and pages
  in that week (`source_weeks`, origin ``canvas``);
- assignments become assessments (`assessments.apply_canvas`), weighted by
  their assignment groups as Canvas computes the course grade.

Incremental: each file and page is remembered with Canvas's version
(`canvas_items`), so a second sync downloads only what changed. A file
Canvas changed replaces its old source, carrying the student's type and
weeks over. A source the student deleted is not brought back.

Read only: every request is a GET (`client`).
"""

from __future__ import annotations

import hashlib
import io
import json
import logging
from collections.abc import Callable, Iterable, Mapping
from dataclasses import asdict, dataclass, field
from datetime import date, datetime, tzinfo
from typing import IO, Any, BinaryIO, cast
from uuid import UUID

from src.backend.canvas.client import (
    CanvasClient,
    CanvasForbiddenError,
    DownloadTooLargeError,
)
from src.backend.canvas.html_text import to_markdown
from src.backend.common import (
    assessments,
    source_weeks,
    sources_repo,
    storage,
    syllabus_assessments,
    syllabus_sync,
)
from src.backend.common.db import connection, utc_now
from src.backend.common.lifecycle_config import load_lifecycle_policy
from src.backend.common.queries import get
from src.backend.common.schemas.assessments import AssessmentKind
from src.backend.common.schemas.base import SourceType
from src.backend.ingest.extract import INGESTABLE_MIME_TYPES, resolve_mime_type

logger = logging.getLogger(__name__)

_FILE = "canvas"
_MARKDOWN = "text/markdown"

Progress = Callable[[str, int, int], None]


@dataclass
class SyncReport:
    """What one sync did, shown on the course and kept for the next visit."""

    added: int = 0
    updated: int = 0
    unchanged: int = 0
    # Files and pages not taken, each {"name", "reason"}.
    skipped: list[dict[str, str]] = field(default_factory=list)
    assignments: int = 0
    announcements: int = 0
    weeks: int = 0
    notes: list[str] = field(default_factory=list)

    def as_json(self) -> str:
        return json.dumps(asdict(self))


@dataclass(frozen=True)
class _Item:
    """One Canvas file, page or syllabus a sync may store."""

    kind: str
    key: str
    version: str
    name: str
    mime_type: str
    source_type: SourceType | None
    size: int | None = None
    url: str | None = None
    text: str | None = None
    locked: str | None = None


@dataclass(frozen=True)
class _Known:
    source_id: UUID | None
    version: str | None
    state: str


# --- what Canvas says -------------------------------------------------------


def _modules(client: CanvasClient, canvas_id: int) -> list[dict[str, Any]]:
    try:
        modules = list(
            client.paginate(f"courses/{canvas_id}/modules", [("include[]", "items")])
        )
    except CanvasForbiddenError:
        return []
    for module in modules:
        if module.get("items") is None:
            # Canvas leaves a large module's items out of the listing.
            try:
                module["items"] = list(
                    client.paginate(f"courses/{canvas_id}/modules/{module['id']}/items")
                )
            except CanvasForbiddenError:
                module["items"] = []
    return modules


def module_weeks(
    modules: Iterable[Mapping[str, Any]],
) -> dict[tuple[str, str], set[int]]:
    """(kind, canvas key) -> the weeks of the modules that hold it. Only a
    module that names a week counts: "Module 3" is not week 3."""
    weeks: dict[tuple[str, str], set[int]] = {}
    for module in modules:
        week = source_weeks.filename_week(str(module.get("name") or ""))
        if week is None:
            continue
        for entry in module.get("items") or []:
            if entry.get("type") == "File" and entry.get("content_id") is not None:
                weeks.setdefault(("file", str(entry["content_id"])), set()).add(week)
            elif entry.get("type") == "Page" and entry.get("page_url"):
                weeks.setdefault(("page", str(entry["page_url"])), set()).add(week)
    return weeks


def _file_item(raw: Mapping[str, Any]) -> _Item:
    name = str(raw.get("display_name") or raw.get("filename") or f"file-{raw['id']}")
    locked = None
    if raw.get("locked_for_user") or raw.get("hidden_for_user"):
        locked = "locked in Canvas"
    elif not raw.get("url"):
        locked = "Canvas gives no download"
    return _Item(
        kind="file",
        key=str(raw["id"]),
        version=str(raw.get("updated_at") or raw.get("modified_at") or ""),
        name=name,
        mime_type=resolve_mime_type(name, raw.get("content-type")),
        source_type=None,
        size=raw.get("size") if isinstance(raw.get("size"), int) else None,
        url=raw.get("url") or None,
        locked=locked,
    )


def _files(
    client: CanvasClient,
    canvas_id: int,
    modules: list[dict[str, Any]],
    report: SyncReport,
) -> list[_Item]:
    try:
        raw = list(client.paginate(f"courses/{canvas_id}/files"))
    except CanvasForbiddenError:
        report.notes.append(
            "The course's Files page is hidden from students, so only the files "
            "placed in modules were synced."
        )
        raw = []
        linked = {
            str(entry["content_id"])
            for module in modules
            for entry in module.get("items") or []
            if entry.get("type") == "File" and entry.get("content_id") is not None
        }
        for file_id in sorted(linked):
            try:
                raw.append(client.get(f"courses/{canvas_id}/files/{file_id}"))
            except CanvasForbiddenError:
                continue
    return [_file_item(entry) for entry in raw if entry.get("id") is not None]


def _safe_name(title: str) -> str:
    return title.replace("/", "-").replace("\\", "-").strip() or "Untitled page"


def _pages(
    client: CanvasClient, canvas_id: int, modules: list[dict[str, Any]]
) -> list[_Item]:
    slugs = list(
        dict.fromkeys(
            str(entry["page_url"])
            for module in modules
            for entry in module.get("items") or []
            if entry.get("type") == "Page" and entry.get("page_url")
        )
    )
    pages: list[_Item] = []
    for slug in slugs:
        try:
            page = client.get(f"courses/{canvas_id}/pages/{slug}")
        except CanvasForbiddenError:
            continue
        title = str(page.get("title") or slug)
        text = to_markdown(str(page.get("body") or ""), title=title)
        pages.append(
            _Item(
                kind="page",
                key=slug,
                version=str(page.get("updated_at") or ""),
                name=f"{_safe_name(title)}.md",
                mime_type=_MARKDOWN,
                source_type=SourceType.NOTES,
                text=text,
                locked="locked in Canvas" if page.get("locked_for_user") else None,
            )
        )
    return pages


def _announcements(
    client: CanvasClient, canvas_id: int, report: SyncReport
) -> list[_Item]:
    """Course announcements as Markdown sources: scope changes, errata and
    review hints a professor posts outside the files and modules."""
    try:
        raw = list(
            client.paginate(
                f"courses/{canvas_id}/discussion_topics",
                [("only_announcements", "true")],
            )
        )
    except CanvasForbiddenError:
        report.notes.append("Canvas does not show this account the announcements.")
        return []
    items: list[_Item] = []
    for announcement in raw:
        title = str(announcement.get("title") or "Announcement")
        body = to_markdown(str(announcement.get("message") or ""), title=title)
        if not body.strip():
            continue
        posted = str(announcement.get("posted_at") or "")
        text = f"# {title}\n\nPosted: {posted}\n\n{body}" if posted else body
        items.append(
            _Item(
                kind="announcement",
                key=str(announcement["id"]),
                version=str(announcement.get("updated_at") or posted),
                name=f"Announcement - {_safe_name(title)}.md",
                mime_type=_MARKDOWN,
                source_type=SourceType.NOTES,
                text=text,
                locked=(
                    "locked in Canvas" if announcement.get("locked_for_user") else None
                ),
            )
        )
    return items


def _syllabus(course: Mapping[str, Any]) -> _Item | None:
    body = str(course.get("syllabus_body") or "")
    text = to_markdown(body, title=f"{course.get('name') or 'Course'} syllabus")
    if not body.strip() or not text.strip() or text.count("\n") < 2:
        return None
    code = str(course.get("course_code") or "Course")
    return _Item(
        kind="syllabus",
        key="syllabus",
        version=hashlib.sha256(body.encode("utf-8")).hexdigest(),
        name=f"{_safe_name(code)} syllabus (Canvas).md",
        mime_type=_MARKDOWN,
        source_type=SourceType.SYLLABUS,
        text=text,
    )


# --- assignments ------------------------------------------------------------


def _counted(assignment: Mapping[str, Any]) -> bool:
    points = assignment.get("points_possible")
    return (
        isinstance(points, int | float)
        and points > 0
        and not assignment.get("omit_from_final_grade")
        and assignment.get("grading_type") != "not_graded"
    )


def _kind(assignment: Mapping[str, Any], group: str) -> AssessmentKind:
    kind = syllabus_assessments.kind_of(str(assignment.get("name") or ""))
    if kind == "other":
        kind = syllabus_assessments.kind_of(group)
    if kind != "other":
        return kind
    types = set(assignment.get("submission_types") or [])
    if "online_quiz" in types:
        return "quiz"
    if "discussion_topic" in types:
        return "participation"
    return "assignment"


def _due(value: Any, zone: tzinfo | None) -> tuple[date | None, str | None]:
    """Canvas's UTC due time as a local date and time."""
    if not value:
        return None, None
    try:
        moment = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except ValueError:
        return None, None
    local = moment.astimezone(zone)
    return local.date(), local.strftime("%H:%M")


def read_assignments(
    groups: Iterable[Mapping[str, Any]],
    *,
    group_weighted: bool,
    zone: tzinfo | None = None,
) -> list[assessments.CanvasAssignment]:
    """Assignments with the share of the course grade Canvas gives each.

    With group weights, an assignment's share is its group's weight split
    by points within the group; without, its share of all points. Drop
    rules ("drop the lowest quiz") are not modeled, so a share there is
    the undropped one."""
    groups = [group for group in groups if isinstance(group, Mapping)]
    published = [
        (group, assignment)
        for group in groups
        for assignment in group.get("assignments") or []
        if assignment.get("published", True) and assignment.get("id") is not None
    ]
    group_points: dict[Any, float] = {}
    for group, assignment in published:
        if _counted(assignment):
            group_points[group.get("id")] = (
                group_points.get(group.get("id"), 0.0) + assignment["points_possible"]
            )
    all_points = sum(group_points.values())
    found: list[assessments.CanvasAssignment] = []
    for group, assignment in published:
        points = assignment.get("points_possible")
        weight: float | None = None
        if _counted(assignment):
            if group_weighted:
                share = group.get("group_weight") or 0
                weight = share * points / group_points[group.get("id")]
            elif all_points:
                weight = 100 * points / all_points
        submission = assignment.get("submission") or {}
        excused = bool(submission.get("excused"))
        score = submission.get("score")
        grade = (
            min(200.0, round(100 * score / points, 2))
            if isinstance(score, int | float)
            and isinstance(points, int | float)
            and points > 0
            and not excused
            else None
        )
        due_date, due_time = _due(assignment.get("due_at"), zone)
        group_name = str(group.get("name") or "") or None
        found.append(
            assessments.CanvasAssignment(
                canvas_id=int(assignment["id"]),
                title=str(assignment.get("name") or "Assignment")[:200],
                kind=_kind(assignment, group_name or ""),
                group=group_name[:200] if group_name else None,
                due_date=due_date,
                due_time=due_time,
                weight=round(min(weight, 100.0), 2) if weight is not None else None,
                grade=grade,
                done=excused
                or bool(submission.get("submitted_at"))
                or submission.get("workflow_state")
                in ("submitted", "graded", "pending_review"),
            )
        )
    return found


# --- storing ----------------------------------------------------------------


def _known(course_id: UUID) -> dict[tuple[str, str], _Known]:
    with connection() as conn:
        rows = conn.execute(
            get(_FILE, "course_items"), {"course_id": course_id}
        ).fetchall()
    return {
        (row["kind"], row["canvas_key"]): _Known(
            row["source_id"], row["canvas_version"], row["state"]
        )
        for row in rows
    }


def _remember(
    course_id: UUID,
    item: _Item,
    *,
    source_id: UUID | None,
    state: str,
    note: str | None = None,
) -> None:
    with connection() as conn:
        conn.execute(
            get(_FILE, "put_item"),
            {
                "course_id": course_id,
                "kind": item.kind,
                "canvas_key": item.key,
                "canvas_version": item.version,
                "source_id": source_id,
                "state": state,
                "note": note,
            },
        )
        conn.commit()


def _skip(course_id: UUID, item: _Item, reason: str, report: SyncReport) -> None:
    _remember(course_id, item, source_id=None, state="skipped", note=reason)
    report.skipped.append({"name": item.name, "reason": reason})


def _shared(course_id: UUID, source_id: UUID) -> int:
    with connection() as conn:
        row = conn.execute(
            get(_FILE, "items_for_source"),
            {"course_id": course_id, "source_id": source_id},
        ).fetchone()
    return int(row["n"]) if row else 0


def _replace(course_id: UUID, old: UUID, new: UUID) -> None:
    """Carry the student's hand-set weeks to the new version, then remove
    the old one unless another Canvas item still points at it. Deleting it
    sets this item's old row to no source, which `_remember` has already
    moved to the new one."""
    with connection() as conn:
        weeks = source_weeks.user_weeks(conn, old)
        if weeks is not None:
            source_weeks.set_user_weeks(conn, new, weeks)
        conn.commit()
    if _shared(course_id, old) == 0:
        sources_repo.delete_source(course_id, old)


def _store(
    client: CanvasClient,
    course_id: UUID,
    item: _Item,
    known: _Known | None,
    report: SyncReport,
    max_bytes: int,
) -> UUID | None:
    """Store one file or page if it is new or changed. Returns its source."""
    if known is not None and known.state == "stored" and known.source_id is None:
        # The student deleted it: a sync does not bring it back.
        return None
    if (
        known is not None
        and known.version == item.version
        and (known.state == "skipped" or known.source_id is not None)
    ):
        report.unchanged += 1
        return known.source_id
    if item.locked:
        _skip(course_id, item, item.locked, report)
        return None
    if item.mime_type not in INGESTABLE_MIME_TYPES:
        _skip(course_id, item, "not a file type Stacks reads", report)
        return None
    if item.size is not None and item.size > max_bytes:
        _skip(course_id, item, "larger than the upload limit", report)
        return None
    if item.text is not None and not item.text.strip():
        _skip(course_id, item, "the page has no text", report)
        return None
    previous = known.source_id if known is not None else None
    source_type = item.source_type
    if previous is not None:
        current = sources_repo.get_source(course_id, previous)
        if current is not None:
            source_type = current.source_type
    stream: IO[bytes]
    try:
        if item.text is not None:
            stream = io.BytesIO(item.text.encode("utf-8"))
        else:
            assert item.url is not None
            stream = client.download(item.url, max_bytes=max_bytes)
    except DownloadTooLargeError:
        _skip(course_id, item, "larger than the upload limit", report)
        return None
    except CanvasForbiddenError:
        _skip(course_id, item, "Canvas would not let this account download it", report)
        return None
    try:
        stored = sources_repo.upload_source(
            course_id,
            filename=storage.sanitize_display_name(item.name),
            mime_type=item.mime_type,
            source_type=source_type,
            stream=cast(BinaryIO, stream),
        )
        source_id = stored.source_id
    except sources_repo.DuplicateSourceError as duplicate:
        # Already here: picked by hand, or the same bytes as another item.
        source_id = duplicate.source_id
    except storage.EmptyUploadError:
        _skip(course_id, item, "the file is empty", report)
        return None
    except storage.RawUploadLimitExceededError:
        _skip(course_id, item, "larger than the upload limit", report)
        return None
    finally:
        stream.close()
    _remember(course_id, item, source_id=source_id, state="stored")
    if previous is not None and previous != source_id:
        _replace(course_id, previous, source_id)
        report.updated += 1
    elif previous is None:
        report.added += 1
    else:
        report.unchanged += 1
    return source_id


# --- the sync ---------------------------------------------------------------


@dataclass(frozen=True)
class Link:
    course_id: UUID
    host: str
    canvas_course_id: int


def link_for(course_id: UUID) -> Link | None:
    with connection() as conn:
        row = conn.execute(get(_FILE, "get_link"), {"course_id": course_id}).fetchone()
    if row is None:
        return None
    return Link(row["course_id"], row["host"], int(row["canvas_course_id"]))


def _record(course_id: UUID, result: Mapping[str, Any], *, synced: bool) -> None:
    with connection() as conn:
        conn.execute(
            get(_FILE, "record_result"),
            {
                "course_id": course_id,
                "result": json.dumps(result),
                "synced_at": utc_now() if synced else None,
            },
        )
        conn.commit()


def sync_course(
    client: CanvasClient,
    course_id: UUID,
    *,
    progress: Progress | None = None,
    zone: tzinfo | None = None,
) -> SyncReport:
    """One full sync of a linked course. Raises CanvasError when Canvas
    cannot be read at all; what was stored before the failure stays."""
    link = link_for(course_id)
    if link is None:
        raise LookupError("this course is not linked to Canvas")
    if link.host != client.host:
        raise LookupError(
            f"this course is linked to {link.host}, not the connected {client.host}"
        )
    tell = progress or (lambda phase, done, total: None)
    report = SyncReport()
    canvas_id = link.canvas_course_id
    tell("Reading the course", 0, 0)
    course = client.get(f"courses/{canvas_id}", [("include[]", "syllabus_body")])
    modules = _modules(client, canvas_id)
    items = _files(client, canvas_id, modules, report)
    items += _pages(client, canvas_id, modules)
    items += _announcements(client, canvas_id, report)
    syllabus = _syllabus(course)
    if syllabus is not None:
        items.append(syllabus)

    known = _known(course_id)
    max_bytes = load_lifecycle_policy().max_raw_upload_bytes
    stored: dict[tuple[str, str], UUID] = {}
    for index, item in enumerate(items):
        tell("Downloading files", index, len(items))
        source_id = _store(
            client, course_id, item, known.get((item.kind, item.key)), report, max_bytes
        )
        if source_id is not None:
            stored[(item.kind, item.key)] = source_id
            if item.kind == "announcement":
                report.announcements += 1
    tell("Downloading files", len(items), len(items))

    placed: dict[UUID, set[int]] = {}
    for key, weeks in module_weeks(modules).items():
        if key in stored:
            placed.setdefault(stored[key], set()).update(weeks)
    report.weeks = len(placed)

    tell("Reading assignments", 0, 0)
    try:
        groups = list(
            client.paginate(
                f"courses/{canvas_id}/assignment_groups",
                [("include[]", "assignments"), ("include[]", "submission")],
            )
        )
    except CanvasForbiddenError:
        groups = None
        report.notes.append("Canvas does not show this account the assignments.")
    with connection() as conn:
        source_weeks.replace_canvas_weeks(conn, course_id, placed)
        if groups is not None:
            report.assignments = assessments.apply_canvas(
                conn,
                course_id,
                read_assignments(
                    groups,
                    group_weighted=bool(course.get("apply_assignment_group_weights")),
                    zone=zone,
                ),
            )
        conn.commit()
    # Canvas now covers some syllabus lines; re-read the syllabus with that.
    syllabus_sync.refresh_safely(course_id)
    if report.added or report.updated:
        from src.backend.ingest import worker

        worker.wakeup()
    _record(course_id, asdict(report), synced=True)
    return report


def record_failure(course_id: UUID, message: str) -> None:
    _record(course_id, {"error": message}, synced=False)
