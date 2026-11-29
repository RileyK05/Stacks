"""A course calendar export: open, dated assessments as all-day events."""

from __future__ import annotations

import re
from datetime import UTC, datetime
from uuid import UUID

from fastapi import APIRouter, Response
from src.backend.api.deps import require_course
from src.backend.common import assessments as assessment_repo
from src.backend.common.db import connection
from src.backend.common.schemas.assessments import Assessment

router = APIRouter(prefix="/courses/{course_id}", tags=["calendar"])


def _escape(value: str) -> str:
    return (
        value.replace("\\", "\\\\")
        .replace(";", "\\;")
        .replace(",", "\\,")
        .replace("\r\n", "\\n")
        .replace("\n", "\\n")
    )


def _fold(line: str) -> str:
    """RFC 5545 lines are at most 75 octets; continuation starts with space."""
    if len(line) <= 74:
        return line
    parts = [line[:74]]
    rest = line[74:]
    while rest:
        parts.append(" " + rest[:73])
        rest = rest[73:]
    return "\r\n".join(parts)


def _event(item: Assessment, course_name: str) -> list[str]:
    assert item.due_date is not None
    description = f"{course_name} · {item.kind.replace('_', ' ')}"
    if item.weight is not None:
        description += f" · {item.weight:.0f}% of the grade"
    if item.due_time:
        description += f" · due {item.due_time}"
    return [
        "BEGIN:VEVENT",
        f"UID:{item.assessment_id}@stacks.local",
        f"DTSTAMP:{datetime.now(UTC).strftime('%Y%m%dT%H%M%SZ')}",
        f"DTSTART;VALUE=DATE:{item.due_date.strftime('%Y%m%d')}",
        f"SUMMARY:{_escape(item.title)}",
        f"DESCRIPTION:{_escape(description)}",
        "STATUS:CONFIRMED",
        "END:VEVENT",
    ]


@router.get("/calendar.ics", response_class=Response)
def course_calendar(course_id: UUID) -> Response:
    course = require_course(course_id)
    with connection() as conn:
        items = assessment_repo.list_assessments(conn, course_id)
    events: list[str] = []
    for item in items:
        if item.status != "open" or item.due_date is None:
            continue
        events.extend(_event(item, course.name))
    lines = [
        "BEGIN:VCALENDAR",
        "VERSION:2.0",
        "PRODID:-//Stacks//Course calendar//EN",
        f"X-WR-CALNAME:{_escape(course.name)}",
        *events,
        "END:VCALENDAR",
        "",
    ]
    body = "\r\n".join(_fold(line) for line in lines)
    safe = re.sub(r"[^A-Za-z0-9._-]+", "-", course.name).strip("-") or "course"
    return Response(
        content=body,
        media_type="text/calendar; charset=utf-8",
        headers={
            "Content-Disposition": f'attachment; filename="{safe}.ics"',
            "Cache-Control": "private, no-store",
        },
    )
