"""Canvas LMS, read only: connect an account, link courses, sync them."""

from __future__ import annotations

from datetime import datetime
from typing import Any, Literal
from uuid import UUID

from fastapi import APIRouter, HTTPException, status
from pydantic import BaseModel, Field
from src.backend.api.deps import require_course
from src.backend.canvas import account, service
from src.backend.canvas.client import (
    CanvasAuthError,
    CanvasError,
    CanvasHostError,
    CanvasUnavailableError,
)
from src.backend.common.db import connection
from src.backend.common.schemas.assessments import Assessment

router = APIRouter(tags=["canvas"])


class CanvasConnection(BaseModel):
    connected: bool
    host: str | None = None
    user_name: str | None = None
    # "token": a personal access token. "session": a Canvas sign-in window.
    method: Literal["token", "session"] | None = None


class CanvasConnect(BaseModel):
    host: str = Field(min_length=1, max_length=300)
    token: str = Field(min_length=1, max_length=500)


class CanvasSessionConnect(BaseModel):
    host: str = Field(min_length=1, max_length=300)
    # The sign-in window's cookies for the site, as one Cookie header.
    cookie: str = Field(min_length=1, max_length=16_000)


class CanvasCourseView(BaseModel):
    canvas_course_id: int
    name: str
    course_code: str | None
    term: str | None
    course_id: UUID | None


class CanvasLinkRequest(BaseModel):
    # An existing course to link; omitted, a new course is created.
    course_id: UUID | None = None


class CanvasSkipped(BaseModel):
    name: str
    reason: str


class CanvasSyncResult(BaseModel):
    added: int = 0
    updated: int = 0
    unchanged: int = 0
    skipped: list[CanvasSkipped] = Field(default_factory=list)
    assignments: int = 0
    announcements: int = 0
    weeks: int = 0
    notes: list[str] = Field(default_factory=list)
    error: str | None = None


class CanvasJob(BaseModel):
    state: Literal["queued", "running", "done", "failed"]
    phase: str
    done: int
    total: int
    error: str | None


class CanvasCourseLink(BaseModel):
    """A course's Canvas link, its last sync, and a sync in progress."""

    linked: bool
    host: str | None = None
    canvas_course_id: int | None = None
    canvas_name: str | None = None
    last_synced_at: datetime | None = None
    last_result: CanvasSyncResult | None = None
    job: CanvasJob | None = None


def _failure(err: CanvasError) -> HTTPException:
    if isinstance(err, CanvasHostError):
        return HTTPException(status.HTTP_400_BAD_REQUEST, str(err))
    if isinstance(err, account.NotConnectedError):
        return HTTPException(status.HTTP_409_CONFLICT, str(err))
    if isinstance(err, CanvasAuthError):
        return HTTPException(status.HTTP_401_UNAUTHORIZED, str(err))
    if isinstance(err, CanvasUnavailableError):
        return HTTPException(status.HTTP_502_BAD_GATEWAY, str(err))
    return HTTPException(status.HTTP_400_BAD_REQUEST, str(err))


def _job(course_id: UUID) -> CanvasJob | None:
    current = service.job(course_id)
    if current is None:
        return None
    return CanvasJob(
        state=current.state,  # type: ignore[arg-type]
        phase=current.phase,
        done=current.done,
        total=current.total,
        error=current.error,
    )


def _course_link(course_id: UUID) -> CanvasCourseLink:
    link = service.link_state(course_id)
    if link is None:
        return CanvasCourseLink(linked=False)
    result: dict[str, Any] | None = link.last_result
    return CanvasCourseLink(
        linked=True,
        host=link.host,
        canvas_course_id=link.canvas_course_id,
        canvas_name=link.canvas_name,
        last_synced_at=link.last_synced_at,
        last_result=CanvasSyncResult.model_validate(result) if result else None,
        job=_job(course_id),
    )


def _connection(current: account.CanvasAccount | None) -> CanvasConnection:
    if current is None:
        return CanvasConnection(connected=False)
    return CanvasConnection(
        connected=True,
        host=current.host,
        user_name=current.user_name,
        method=current.method,
    )


@router.get("/canvas/connection")
def get_connection() -> CanvasConnection:
    return _connection(account.current())


@router.put("/canvas/connection")
def connect(payload: CanvasConnect) -> CanvasConnection:
    """Check the token with Canvas and keep it in the OS credential store.
    Stacks only reads from Canvas: it never submits, posts or changes
    anything there."""
    try:
        return _connection(account.connect(payload.host, payload.token))
    except CanvasError as err:
        raise _failure(err) from err


@router.put("/canvas/session")
def connect_session(payload: CanvasSessionConnect) -> CanvasConnection:
    """Keep a Canvas sign-in window's session, for schools that turn access
    tokens off. 401 while the window has not finished signing in."""
    try:
        return _connection(account.connect_session(payload.host, payload.cookie))
    except CanvasError as err:
        raise _failure(err) from err


@router.delete("/canvas/connection", status_code=status.HTTP_204_NO_CONTENT)
def disconnect() -> None:
    """Forget the token. Linked courses keep their links and material."""
    account.disconnect()


@router.get("/canvas/courses")
def list_canvas_courses() -> list[CanvasCourseView]:
    """The student's current Canvas courses, and which course here follows
    each."""
    try:
        with account.client() as client:
            found = service.canvas_courses(client)
    except CanvasError as err:
        raise _failure(err) from err
    return [
        CanvasCourseView.model_validate(item, from_attributes=True) for item in found
    ]


@router.post(
    "/canvas/courses/{canvas_course_id}/link", status_code=status.HTTP_201_CREATED
)
def link_canvas_course(
    canvas_course_id: int, payload: CanvasLinkRequest
) -> CanvasCourseLink:
    """Follow a Canvas course from a new course (or `course_id`) and start
    its first sync."""
    try:
        with account.client() as client:
            course_id = service.link_course(client, canvas_course_id, payload.course_id)
    except service.AlreadyLinkedError as err:
        raise HTTPException(
            status.HTTP_409_CONFLICT,
            f"That Canvas course is already linked (course {err.course_id}).",
        ) from err
    except LookupError as err:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "course not found") from err
    except CanvasError as err:
        raise _failure(err) from err
    service.start_sync(course_id)
    return _course_link(course_id)


@router.get("/courses/{course_id}/canvas")
def course_canvas(course_id: UUID) -> CanvasCourseLink:
    require_course(course_id)
    return _course_link(course_id)


@router.post("/courses/{course_id}/canvas/sync", status_code=status.HTTP_202_ACCEPTED)
def sync_course(course_id: UUID) -> CanvasCourseLink:
    """Start a sync (or return the one already running)."""
    require_course(course_id)
    if service.link_state(course_id) is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "course is not linked to Canvas")
    if account.current() is None:
        raise _failure(account.NotConnectedError())
    service.start_sync(course_id)
    return _course_link(course_id)


@router.delete("/courses/{course_id}/canvas", status_code=status.HTTP_204_NO_CONTENT)
def unlink_course(course_id: UUID) -> None:
    """Stop following Canvas. Synced files and assessments stay."""
    require_course(course_id)
    if not service.unlink_course(course_id):
        raise HTTPException(status.HTTP_404_NOT_FOUND, "course is not linked to Canvas")


@router.post("/canvas/sync", status_code=status.HTTP_202_ACCEPTED)
def sync_all() -> list[UUID]:
    """Start a sync of every linked course. Returns their ids."""
    try:
        return service.start_all()
    except CanvasError as err:
        raise _failure(err) from err


@router.post("/courses/{course_id}/assessments/{assessment_id}/use-canvas")
def use_canvas_again(course_id: UUID, assessment_id: UUID) -> Assessment:
    """Return an edited or dismissed Canvas row to what Canvas last said."""
    from src.backend.common import assessments as repo

    require_course(course_id)
    with connection() as conn:
        restored = repo.use_canvas_again(conn, course_id, assessment_id)
        if restored is None:
            conn.rollback()
            raise HTTPException(
                status.HTTP_409_CONFLICT, "no Canvas assignment backs this assessment"
            )
        conn.commit()
    return restored
