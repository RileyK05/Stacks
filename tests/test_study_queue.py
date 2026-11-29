"""The study queue is deterministic, explainable, and filters by course."""

from __future__ import annotations

from datetime import date, timedelta

import pytest
from tests.factories import add_chunk, make_course
from tests.test_learning import _submit, _suite

# Runs on both dialects: SQLite and the web edition's Postgres (phase 3).
pytestmark = pytest.mark.usefixtures("dialect")


def test_queue_ranks_an_imminent_assessment_and_explains_weak_targets(client):
    course = make_course("Queue Course")
    chunk = add_chunk(course.course_id, "Linear maps preserve addition and scaling.")
    suite = _suite(course.course_id, chunk)
    assert (
        _submit(
            client,
            course.course_id,
            suite,
            [1, 0],
            confidence=["confident", "unsure"],
        ).status_code
        == 200
    )
    due = date.today() + timedelta(days=3)
    created = client.post(
        f"/courses/{course.course_id}/assessments",
        json={
            "title": "Midterm 1",
            "kind": "exam",
            "due_date": due.isoformat(),
            "weight": 30,
        },
    )
    assert created.status_code == 201, created.text

    first = client.get("/study/queue?days=7&limit=10")
    assert first.status_code == 200
    data = first.json()
    kinds = {item["kind"] for item in data["items"]}
    assert {"assessment", "review"} <= kinds
    assessment = next(item for item in data["items"] if item["kind"] == "assessment")
    assert assessment["title"] == "Prepare for Midterm 1"
    assert "3 days" in assessment["reason"]
    assert "30% of the grade" in assessment["reason"]
    review = next(item for item in data["items"] if item["kind"] == "review")
    assert review["title"] == "Review Linearity"
    assert "confident miss" in review["reason"]
    assert review["action"]["href"].endswith("?tab=memory")

    again = client.get("/study/queue?days=7&limit=10")
    assert again.json() == data


def test_the_course_queue_is_scoped_and_empty_courses_have_no_items(client):
    course = make_course("Empty Queue")
    other = make_course("Other Queue")
    chunk = add_chunk(other.course_id, "Course evidence.")
    suite = _suite(other.course_id, chunk)
    _submit(client, other.course_id, suite, [0, 1])

    empty = client.get(f"/courses/{course.course_id}/study-queue")
    assert empty.status_code == 200
    assert empty.json()["items"] == []

    scoped = client.get(f"/courses/{other.course_id}/study-queue?limit=10")
    assert scoped.status_code == 200
    assert scoped.json()["items"]
    assert all(
        item["course_id"] == str(other.course_id) for item in scoped.json()["items"]
    )
