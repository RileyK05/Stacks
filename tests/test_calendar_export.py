"""A course's dated assessments export as a standard .ics calendar."""

from __future__ import annotations

import pytest
from tests.factories import make_course

# Runs on both dialects: SQLite and the web edition's Postgres (phase 3).
pytestmark = pytest.mark.usefixtures("dialect")


def test_calendar_export_lists_open_dated_assessments(client):
    course = make_course("History 210")
    created = client.post(
        f"/courses/{course.course_id}/assessments",
        json={
            "title": "Midterm Exam",
            "kind": "exam",
            "due_date": "2026-10-14",
            "weight": 30,
        },
    )
    assert created.status_code == 201, created.text
    missing = client.post(
        f"/courses/{course.course_id}/assessments",
        json={"title": "Undated task", "kind": "assignment"},
    )
    assert missing.status_code == 201
    export = client.get(f"/courses/{course.course_id}/calendar.ics")
    assert export.status_code == 200
    assert export.headers["content-type"].startswith("text/calendar")
    body = export.text
    assert "BEGIN:VCALENDAR" in body
    assert "X-WR-CALNAME:History 210" in body
    assert "DTSTART;VALUE=DATE:20261014" in body
    assert "SUMMARY:Midterm Exam" in body
    assert "Undated task" not in body
    assert "ANSWER" not in body


def test_calendar_export_rejects_an_unknown_course(client):
    response = client.get("/courses/00000000-0000-0000-0000-000000000000/calendar.ics")
    assert response.status_code == 404
