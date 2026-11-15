"""Recompute everything read from a course's syllabus.

The syllabus places readings in weeks (`source_weeks`) and lists what the
course is graded on (`assessments`). Both are derived data: they are
recomputed whenever the course's sources change (indexing, a type change,
a removal), never edited in place.
"""

from __future__ import annotations

import logging
from uuid import UUID

from src.backend.common import assessments, source_weeks
from src.backend.common.db import Connection, connection

logger = logging.getLogger(__name__)


def refresh(conn: Connection, course_id: UUID) -> None:
    """The caller commits."""
    source_weeks.refresh_syllabus_weeks(conn, course_id)
    assessments.refresh_syllabus_assessments(conn, course_id)


def refresh_safely(course_id: UUID) -> None:
    """Best-effort refresh on its own connection: derived metadata must
    never fail the ingestion or edit that triggered it. Each part commits
    on its own, so one failing does not hold back the other."""
    for name, step in (
        ("weeks", source_weeks.refresh_syllabus_weeks),
        ("assessments", assessments.refresh_syllabus_assessments),
    ):
        try:
            with connection() as conn:
                step(conn, course_id)
                conn.commit()
        except Exception:  # noqa: BLE001 - derived enrichment, never fatal
            logger.exception(
                "syllabus %s refresh failed for course %s", name, course_id
            )
