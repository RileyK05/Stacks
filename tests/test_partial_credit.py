"""Partial credit is reported per required point without changing the
binary observation used for capability memory."""

from __future__ import annotations

import pytest
from src.backend.common.db import connection
from src.backend.common.schemas.learning import PracticeQuestion
from src.backend.student_model import learning, short_answer_judge
from tests.factories import add_chunk, make_course
from tests.test_learning import _submit, _suite, _target

# Runs on both dialects: SQLite and the web edition's Postgres (phase 3).
pytestmark = pytest.mark.usefixtures("dialect")


def test_a_written_answer_reports_the_points_it_covered(client, monkeypatch):
    course = make_course()
    chunk = add_chunk(course.course_id, "Linear maps preserve addition and scaling.")
    question = PracticeQuestion(
        format="short_answer",
        prompt="Explain linearity.",
        expected="It preserves addition and scalar multiplication.",
        points=["Preserves addition", "Preserves scalar multiplication"],
        sources=[1],
        topic="Linearity",
        capability="explanation",
    )
    with connection() as conn:
        suite = learning.create_suite(
            conn, course.course_id, "Partial", [question], (chunk,), {"by": "test"}
        )
        conn.commit()
    monkeypatch.setattr(short_answer_judge, "judge", lambda *args: {})
    run = _submit(
        client,
        course.course_id,
        suite,
        ["It preserves addition."],
        confidence=["unsure"],
    )
    assert run.status_code == 200, run.text
    body = run.json()
    assert body["results"] == [False]
    assert body["points_possible"] == [2]
    assert body["points_earned"] == [1]
    assert body["missed_points"] == [["Preserves scalar multiplication"]]
    # Display only: the capability observation stays binary.
    assert _target(client, course.course_id, "explanation")["proficiency"] == 0


def test_a_multiple_choice_question_is_one_point(client):
    course = make_course()
    chunk = add_chunk(course.course_id, "Course evidence.")
    suite = _suite(course.course_id, chunk)
    run = _submit(client, course.course_id, suite, [0, 1])
    assert run.status_code == 200
    assert run.json()["points_possible"] == [1, 1]
    assert run.json()["points_earned"] == [1, 1]
    wrong = _submit(client, course.course_id, suite, [1, 0])
    assert wrong.status_code == 200
    assert wrong.json()["points_earned"] == [0, 0]
