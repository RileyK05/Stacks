"""What to study next: a deterministic queue across deadlines, weak topics,
missing readings, and open checks."""

from __future__ import annotations

from datetime import date
from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Query
from src.backend.api.deps import require_course
from src.backend.common.db import connection
from src.backend.common.schemas.study import StudyQueue
from src.backend.student_model import study_queue

router = APIRouter(tags=["study"])


@router.get("/study/queue", response_model=StudyQueue)
def whole_library_queue(
    days: Annotated[int, Query(ge=1, le=30)] = 7,
    limit: Annotated[int, Query(ge=1, le=20)] = 6,
    course_id: UUID | None = None,
) -> StudyQueue:
    if course_id is not None:
        require_course(course_id)
    with connection() as conn:
        return study_queue.build(
            conn, date.today(), days=days, limit=limit, course_id=course_id
        )


@router.get("/courses/{course_id}/study-queue", response_model=StudyQueue)
def course_queue(
    course_id: UUID,
    days: Annotated[int, Query(ge=1, le=30)] = 7,
    limit: Annotated[int, Query(ge=1, le=20)] = 6,
) -> StudyQueue:
    require_course(course_id)
    with connection() as conn:
        return study_queue.build(
            conn, date.today(), days=days, limit=limit, course_id=course_id
        )
