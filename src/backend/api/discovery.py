"""Finding things: the library at a glance, and one search across it.

Everything here is read-only and local. Search returns the place each hit
lives, never a model summary, so the frontend can show exactly which file,
chat, artifact or deadline matched.
"""

from __future__ import annotations

from datetime import date, datetime, timedelta
from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Query
from pydantic import BaseModel
from src.backend.common import assessments as assessment_repo
from src.backend.common import discovery_repo
from src.backend.common.db import connection
from src.backend.common.schemas.assessments import UpcomingAssessment

router = APIRouter(tags=["discovery"])


class LibraryCounts(BaseModel):
    courses: int
    sources: int
    indexed_sources: int
    artifacts: int
    chats: int
    assistant_threads: int
    notes: int
    assessments_open: int


class LibraryCourseView(BaseModel):
    course_id: UUID
    name: str
    created_at: datetime
    source_count: int
    indexed_source_count: int
    artifact_count: int
    chat_count: int
    last_activity_at: datetime | None
    next_due: date | None


class RecentChatView(BaseModel):
    conversation_id: str
    title: str
    course_id: UUID
    course_name: str
    message_count: int
    updated_at: datetime | None


class RecentArtifactView(BaseModel):
    artifact_id: UUID
    title: str
    kind: str
    course_id: UUID
    course_name: str
    updated_at: datetime | None


class RecentThreadView(BaseModel):
    thread_id: str
    title: str
    message_count: int
    updated_at: datetime | None


class LibraryOverview(BaseModel):
    counts: LibraryCounts
    courses: list[LibraryCourseView]
    upcoming: list[UpcomingAssessment]
    recent_chats: list[RecentChatView]
    recent_artifacts: list[RecentArtifactView]
    recent_threads: list[RecentThreadView]


class SearchHitView(BaseModel):
    kind: discovery_repo.SearchKind
    target_id: str
    title: str
    snippet: str | None = None
    course_id: UUID | None = None
    course_name: str | None = None
    source_id: UUID | None = None
    updated_at: datetime | None = None


class SearchResponse(BaseModel):
    query: str
    results: list[SearchHitView]


@router.get("/overview", response_model=LibraryOverview)
def library_overview(
    days: Annotated[int, Query(ge=1, le=60)] = 14,
) -> LibraryOverview:
    """What the library holds, what is due soon, and what changed lately."""
    today = date.today()
    with connection() as conn:
        counts = discovery_repo.counts(conn)
        courses = discovery_repo.courses(conn, today)
        recent_chats = discovery_repo.recent_chats(conn, limit=6)
        recent_artifacts = discovery_repo.recent_artifacts(conn, limit=6)
        recent_threads = discovery_repo.recent_threads(conn, limit=5)
        upcoming = assessment_repo.upcoming(
            conn, today, today + timedelta(days=days - 1)
        )
    return LibraryOverview(
        counts=LibraryCounts(**counts),
        courses=[LibraryCourseView(**course) for course in courses],
        upcoming=upcoming,
        recent_chats=[RecentChatView(**chat) for chat in recent_chats],
        recent_artifacts=[
            RecentArtifactView(**artifact) for artifact in recent_artifacts
        ],
        recent_threads=[RecentThreadView(**thread) for thread in recent_threads],
    )


@router.get("/search", response_model=SearchResponse)
def search(
    q: Annotated[str, Query(min_length=1, max_length=200)],
    limit: Annotated[int, Query(ge=1, le=25)] = 8,
) -> SearchResponse:
    """One case-insensitive search over the whole local library."""
    query = " ".join(q.split())
    if not query:
        return SearchResponse(query="", results=[])
    with connection() as conn:
        hits = discovery_repo.search(conn, query, limit=limit)
    return SearchResponse(
        query=query,
        results=[SearchHitView(**hit.__dict__) for hit in hits],
    )
