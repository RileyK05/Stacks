"""Persistent flashcard review state, due queues, and quiz-to-cards."""

from __future__ import annotations

from uuid import UUID

from fastapi import APIRouter, HTTPException, status
from pydantic import BaseModel
from src.backend.api.artifacts import ArtifactView, _view
from src.backend.api.deps import require_course
from src.backend.common import artifacts_repo
from src.backend.common.db import connection
from src.backend.common.schemas.flashcards import (
    FlashcardQueue,
    FlashcardReviewRequest,
    FlashcardStateView,
)
from src.backend.student_model import flashcards

router = APIRouter(tags=["flashcards"])


class FlashcardDue(BaseModel):
    due_count: int


@router.get("/courses/{course_id}/flashcards/due", response_model=FlashcardDue)
def due_flashcards(course_id: UUID) -> FlashcardDue:
    require_course(course_id)
    with connection() as conn:
        return FlashcardDue(due_count=flashcards.due_count(conn, course_id))


@router.get(
    "/courses/{course_id}/flashcards/{artifact_id}", response_model=FlashcardQueue
)
def flashcard_queue(course_id: UUID, artifact_id: UUID) -> FlashcardQueue:
    require_course(course_id)
    with connection() as conn:
        try:
            return flashcards.queue(conn, course_id, artifact_id)
        except LookupError as err:
            raise HTTPException(404, str(err)) from err


@router.post(
    "/courses/{course_id}/flashcards/{artifact_id}/review",
    response_model=FlashcardStateView,
)
def review_flashcard(
    course_id: UUID, artifact_id: UUID, payload: FlashcardReviewRequest
) -> FlashcardStateView:
    require_course(course_id)
    with connection() as conn:
        try:
            result = flashcards.review(
                conn, course_id, artifact_id, payload.card_key, payload.rating
            )
        except LookupError as err:
            raise HTTPException(404, str(err)) from err
        conn.commit()
        return result


@router.post(
    "/courses/{course_id}/practice/runs/{run_id}/flashcards",
    response_model=ArtifactView,
    status_code=status.HTTP_201_CREATED,
)
def flashcards_from_run(course_id: UUID, run_id: UUID) -> ArtifactView:
    """Turn the missed questions of a completed attempt into a deck."""
    require_course(course_id)
    with connection() as conn:
        try:
            content, sources, count = flashcards.deck_from_run(conn, course_id, run_id)
        except LookupError as err:
            raise HTTPException(404, str(err)) from err
        except ValueError as err:
            raise HTTPException(422, str(err)) from err
    created = artifacts_repo.create(
        course_id,
        kind="flashcards",
        title=f"Missed questions · {count} card{'s' if count != 1 else ''}",
        content=content,
        sources=sources,
        origin={"by": "you", "from_run": str(run_id)},
    )
    return _view(created)
