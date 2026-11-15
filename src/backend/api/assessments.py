"""What a course is graded on, and what is due across courses."""

from __future__ import annotations

from datetime import date, timedelta
from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, HTTPException, Query, status
from pydantic import BaseModel
from src.backend.api.deps import require_course
from src.backend.common import assessments as repo
from src.backend.common.db import connection
from src.backend.common.schemas.assessments import (
    Assessment,
    AssessmentCreate,
    AssessmentUpdate,
    Standing,
    UpcomingAssessment,
)

router = APIRouter(tags=["assessments"])


class CourseAssessments(BaseModel):
    assessments: list[Assessment]
    standing: Standing


@router.get("/courses/{course_id}/assessments")
def list_course_assessments(course_id: UUID) -> CourseAssessments:
    require_course(course_id)
    with connection() as conn:
        rows = repo.list_assessments(conn, course_id)
    return CourseAssessments(assessments=rows, standing=repo.standing(rows))


@router.post("/courses/{course_id}/assessments", status_code=status.HTTP_201_CREATED)
def create_assessment(course_id: UUID, payload: AssessmentCreate) -> Assessment:
    require_course(course_id)
    with connection() as conn:
        created = repo.create_assessment(conn, course_id, payload)
        conn.commit()
    return created


@router.patch("/courses/{course_id}/assessments/{assessment_id}")
def update_assessment(
    course_id: UUID, assessment_id: UUID, payload: AssessmentUpdate
) -> Assessment:
    """Change the fields sent. Editing the title, kind, date, time or weight
    of a syllabus row makes it hand-set; a grade or done state does not."""
    require_course(course_id)
    with connection() as conn:
        try:
            updated = repo.update_assessment(conn, course_id, assessment_id, payload)
        except ValueError as err:
            raise HTTPException(
                status.HTTP_422_UNPROCESSABLE_CONTENT, str(err)
            ) from err
        if updated is None:
            raise HTTPException(status.HTTP_404_NOT_FOUND, "assessment not found")
        conn.commit()
    return updated


@router.post("/courses/{course_id}/assessments/{assessment_id}/use-syllabus")
def use_syllabus_again(course_id: UUID, assessment_id: UUID) -> Assessment:
    """Return an edited or dismissed syllabus row to what the syllabus says.
    409 when the syllabus does not list it (any more)."""
    require_course(course_id)
    with connection() as conn:
        restored = repo.use_syllabus_again(conn, course_id, assessment_id)
        if restored is None:
            conn.rollback()
            raise HTTPException(
                status.HTTP_409_CONFLICT, "the syllabus does not list this assessment"
            )
        conn.commit()
    return restored


@router.delete(
    "/courses/{course_id}/assessments/{assessment_id}",
    status_code=status.HTTP_204_NO_CONTENT,
)
def remove_assessment(course_id: UUID, assessment_id: UUID) -> None:
    """Delete one added by hand; dismiss one the syllabus lists, so it is
    not added back."""
    require_course(course_id)
    with connection() as conn:
        if not repo.remove_assessment(conn, course_id, assessment_id):
            raise HTTPException(status.HTTP_404_NOT_FOUND, "assessment not found")
        conn.commit()


@router.get("/assessments/upcoming")
def upcoming_assessments(
    days: Annotated[int, Query(ge=1, le=366)] = 14,
    start: date | None = None,
) -> list[UpcomingAssessment]:
    """Open, dated assessments of every course from `start` (today by
    default) through the next `days` days."""
    first = start or date.today()
    with connection() as conn:
        return repo.upcoming(conn, first, first + timedelta(days=days - 1))
