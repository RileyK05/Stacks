"""Linking courses to Canvas, and running syncs in the background.

A sync downloads files, so it runs on a worker thread and the API reports
its progress. Syncs run one at a time: a student's "sync all" makes
requests in sequence, as gently as a person clicking through Canvas.
"""

from __future__ import annotations

import json
import logging
import threading
from dataclasses import dataclass, field, replace
from datetime import datetime
from typing import Any
from uuid import UUID

from src.backend.canvas import account
from src.backend.canvas.client import CanvasClient, CanvasError
from src.backend.canvas.sync import record_failure, sync_course
from src.backend.common import courses_repo
from src.backend.common.db import connection, utc_now
from src.backend.common.queries import get

logger = logging.getLogger(__name__)

_FILE = "canvas"


class AlreadyLinkedError(RuntimeError):
    def __init__(self, course_id: UUID) -> None:
        super().__init__(f"already linked to course {course_id}")
        self.course_id = course_id


@dataclass(frozen=True)
class CanvasCourse:
    canvas_course_id: int
    name: str
    course_code: str | None
    term: str | None
    # The course here that follows it, if any.
    course_id: UUID | None


@dataclass(frozen=True)
class LinkState:
    course_id: UUID
    host: str
    canvas_course_id: int
    canvas_name: str
    linked_at: datetime
    last_synced_at: datetime | None
    last_result: dict[str, Any] | None


@dataclass(frozen=True)
class Job:
    """A sync in progress or just finished, for the course's status line."""

    state: str  # "queued" | "running" | "done" | "failed"
    phase: str = ""
    done: int = 0
    total: int = 0
    error: str | None = None
    started_at: datetime = field(default_factory=utc_now)


def _link(row: Any) -> LinkState:
    raw = row["last_result"]
    return LinkState(
        course_id=row["course_id"],
        host=row["host"],
        canvas_course_id=int(row["canvas_course_id"]),
        canvas_name=row["canvas_name"],
        linked_at=row["linked_at"],
        last_synced_at=row["last_synced_at"],
        last_result=json.loads(raw) if isinstance(raw, str) else raw,
    )


def link_state(course_id: UUID) -> LinkState | None:
    with connection() as conn:
        row = conn.execute(get(_FILE, "get_link"), {"course_id": course_id}).fetchone()
    return _link(row) if row is not None else None


def links() -> list[LinkState]:
    with connection() as conn:
        rows = conn.execute(get(_FILE, "links")).fetchall()
    return [_link(row) for row in rows]


def canvas_courses(client: CanvasClient) -> list[CanvasCourse]:
    """The student's current Canvas courses, with the course here that
    follows each. Courses Canvas has closed to the student are left out."""
    linked = {
        link.canvas_course_id: link.course_id
        for link in links()
        if link.host == client.host
    }
    found: list[CanvasCourse] = []
    for raw in client.paginate(
        "courses",
        [
            ("enrollment_state", "active"),
            ("include[]", "term"),
            ("state[]", "available"),
        ],
    ):
        if raw.get("access_restricted_by_date") or raw.get("id") is None:
            continue
        term = raw.get("term") or {}
        found.append(
            CanvasCourse(
                canvas_course_id=int(raw["id"]),
                name=str(raw.get("name") or raw.get("course_code") or raw["id"]),
                course_code=raw.get("course_code"),
                term=term.get("name") if isinstance(term, dict) else None,
                course_id=linked.get(int(raw["id"])),
            )
        )
    return found


def link_course(
    client: CanvasClient, canvas_course_id: int, course_id: UUID | None = None
) -> UUID:
    """Make a course follow a Canvas course: a new course named after it,
    or `course_id`. Raises AlreadyLinkedError, LookupError (no such course
    here), or CanvasError (Canvas will not show it)."""
    course = client.get(f"courses/{canvas_course_id}")
    name = str(course.get("name") or course.get("course_code") or canvas_course_id)
    with connection() as conn:
        taken = conn.execute(
            get(_FILE, "link_by_canvas"),
            {"host": client.host, "canvas_course_id": canvas_course_id},
        ).fetchone()
    if taken is not None:
        raise AlreadyLinkedError(taken["course_id"])
    if course_id is None:
        course_id = courses_repo.create_course(name[:200]).course_id
    elif courses_repo.get_course(course_id) is None:
        raise LookupError("course not found")
    elif link_state(course_id) is not None:
        raise AlreadyLinkedError(course_id)
    with connection() as conn:
        conn.execute(
            get(_FILE, "insert_link"),
            {
                "course_id": course_id,
                "host": client.host,
                "canvas_course_id": canvas_course_id,
                "canvas_name": name[:300],
            },
        )
        conn.commit()
    return course_id


def unlink_course(course_id: UUID) -> bool:
    """Stop following Canvas; everything synced stays."""
    with connection() as conn:
        removed = conn.execute(
            get(_FILE, "delete_link"), {"course_id": course_id}
        ).rowcount
        conn.execute(get(_FILE, "delete_items"), {"course_id": course_id})
        conn.commit()
    with _lock:
        _jobs.pop(course_id, None)
    return bool(removed)


# --- background syncs -------------------------------------------------------

_lock = threading.Lock()
_one_at_a_time = threading.Lock()
_jobs: dict[UUID, Job] = {}
_threads: dict[UUID, threading.Thread] = {}


def job(course_id: UUID) -> Job | None:
    with _lock:
        return _jobs.get(course_id)


def _set(course_id: UUID, **changes: Any) -> None:
    with _lock:
        current = _jobs.get(course_id)
        if current is not None:
            _jobs[course_id] = replace(current, **changes)


def _run(course_id: UUID) -> None:
    with _one_at_a_time:
        _set(course_id, state="running", phase="Connecting")
        try:
            with account.client() as client:
                sync_course(
                    client,
                    course_id,
                    progress=lambda phase, done, total: _set(
                        course_id, phase=phase, done=done, total=total
                    ),
                )
            _set(course_id, state="done", phase="")
        except (CanvasError, LookupError) as err:
            record_failure(course_id, str(err))
            _set(course_id, state="failed", error=str(err))
        except Exception as err:
            logger.exception("Canvas sync failed for course %s", course_id)
            message = (
                f"The sync stopped on an unexpected error ({err.__class__.__name__})."
            )
            record_failure(course_id, message)
            _set(course_id, state="failed", error=message)


def start_sync(course_id: UUID) -> Job:
    """Queue a sync of one linked course; a sync already queued or running
    is returned as it is."""
    with _lock:
        current = _jobs.get(course_id)
        if current is not None and current.state in ("queued", "running"):
            return current
        queued = Job(state="queued")
        _jobs[course_id] = queued
        thread = threading.Thread(
            target=_run, args=(course_id,), name=f"canvas-sync-{course_id}", daemon=True
        )
        _threads[course_id] = thread
    thread.start()
    return queued


def start_all() -> list[UUID]:
    """Queue a sync of every linked course of the connected site."""
    current = account.current()
    if current is None:
        raise account.NotConnectedError()
    started = [link.course_id for link in links() if link.host == current.host]
    for course_id in started:
        start_sync(course_id)
    return started


def wait(timeout: float = 30.0) -> None:
    """Block until every started sync has finished (tests, shutdown)."""
    with _lock:
        threads = list(_threads.values())
    for thread in threads:
        thread.join(timeout)
