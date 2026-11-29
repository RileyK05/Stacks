"""Confidence capture: stored on the run and observation, and summarised as
calibration. It is diagnostic only; proficiency must not move because of it."""

from __future__ import annotations

from uuid import uuid4

import pytest
from src.backend.common.db import connection
from src.backend.student_model import inspection
from tests.factories import add_chunk, make_course
from tests.test_learning import _submit, _suite, _target

# Runs on both dialects: SQLite and the web edition's Postgres (phase 3).
pytestmark = pytest.mark.usefixtures("dialect")


def _calibration(client, course_id) -> dict[tuple[str, str], dict]:
    view = client.get(f"/courses/{course_id}/learning").json()
    return {(cell["topic"], cell["capability"]): cell for cell in view["calibration"]}


def test_confidence_is_stored_on_the_run_and_its_observations(client):
    course = make_course()
    chunk = add_chunk(course.course_id, "Linear maps preserve addition and scaling.")
    test = _suite(course.course_id, chunk)
    run = _submit(
        client,
        course.course_id,
        test,
        [0, 1],
        confidence=["confident", "guess"],
    )
    assert run.status_code == 200, run.text
    assert run.json()["confidence"] == ["confident", "guess"]

    with connection() as conn:
        stored = inspection.rows(conn, "observations", course_id=course.course_id)
    by_index = {row["question_index"]: row["confidence"] for row in stored}
    assert [by_index[0], by_index[1]] == ["confident", "guess"]

    cells = _calibration(client, course.course_id)
    assert cells[("Linearity", "recognition")]["confident_correct"] == 1
    assert cells[("Linearity", "application")]["guess_correct"] == 1
    # Confidence never changes the estimate.
    assert _target(client, course.course_id, "recognition")["proficiency"] == 60
    assert _target(client, course.course_id, "application")["proficiency"] == 60


def test_a_confident_miss_is_distinguished_from_an_unsure_miss(client):
    course = make_course()
    chunk = add_chunk(course.course_id, "Linear maps preserve addition and scaling.")
    test = _suite(course.course_id, chunk)
    assert (
        _submit(
            client,
            course.course_id,
            test,
            [1, 0],
            confidence=["confident", "unsure"],
        ).status_code
        == 200
    )
    cells = _calibration(client, course.course_id)
    assert cells[("Linearity", "recognition")]["confident_wrong"] == 1
    assert cells[("Linearity", "application")]["unsure_wrong"] == 1
    assert sum(cell["confident_wrong"] for cell in cells.values()) == 1


def test_missing_confidence_is_allowed_and_counted_as_unrated(client):
    course = make_course()
    chunk = add_chunk(course.course_id, "Course evidence.")
    test = _suite(course.course_id, chunk)
    run = _submit(client, course.course_id, test, [0, 1])
    assert run.status_code == 200, run.text
    assert run.json()["confidence"] == []
    cells = _calibration(client, course.course_id)
    assert cells[("Linearity", "recognition")]["unrated"] == 1
    assert cells[("Linearity", "application")]["unrated"] == 1


def test_helped_answers_do_not_enter_calibration(client):
    course = make_course()
    chunk = add_chunk(course.course_id, "Course evidence.")
    test = _suite(course.course_id, chunk)
    assert (
        _submit(
            client,
            course.course_id,
            test,
            [0, 1],
            helped=[True, False],
            confidence=["confident", "confident"],
        ).status_code
        == 200
    )
    cells = _calibration(client, course.course_id)
    assert ("Linearity", "recognition") not in cells
    application = cells[("Linearity", "application")]
    assert application["confident_correct"] == 1


def test_confidence_must_match_the_answers(client):
    course = make_course()
    chunk = add_chunk(course.course_id, "Course evidence.")
    test = _suite(course.course_id, chunk)
    run = _submit(
        client,
        course.course_id,
        test,
        [0, 1],
        confidence=["confident"],
    )
    assert run.status_code == 422
    view = client.get(f"/courses/{course.course_id}/learning").json()
    assert view["runs"] == []
    assert view["calibration"] == []


def test_retry_keeps_the_same_confidence_and_rejects_a_different_rating(client):
    course = make_course()
    chunk = add_chunk(course.course_id, "Course evidence.")
    test = _suite(course.course_id, chunk)
    run_id = uuid4()
    first = _submit(
        client,
        course.course_id,
        test,
        [0, 1],
        run_id=run_id,
        confidence=["confident", "unsure"],
    )
    again = _submit(
        client,
        course.course_id,
        test,
        [0, 1],
        run_id=run_id,
        confidence=["confident", "unsure"],
    )
    assert first.status_code == 200 and again.status_code == 200
    assert first.json() == again.json()
    assert (
        _submit(
            client,
            course.course_id,
            test,
            [0, 1],
            run_id=run_id,
            confidence=["guess", "guess"],
        ).status_code
        == 422
    )
