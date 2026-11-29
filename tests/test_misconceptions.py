"""Wrong answers get a small, inspectable pattern: deterministic for written
answers, model-labelled for multiple choice, and never a score change."""

from __future__ import annotations

import json

import pytest
from src.backend.common import provider
from src.backend.common.db import connection
from src.backend.common.schemas.learning import PracticeQuestion
from src.backend.student_model import learning, short_answer_judge
from tests.factories import add_chunk, make_course
from tests.test_learning import _submit, _suite, _target

# Runs on both dialects: SQLite and the web edition's Postgres (phase 3).
pytestmark = pytest.mark.usefixtures("dialect")


def _short_suite(course_id, chunk):
    question = PracticeQuestion(
        format="short_answer",
        prompt="Explain why a linear map preserves addition.",
        expected="It preserves addition and scalar multiplication.",
        points=["Preserves addition", "Preserves scalar multiplication"],
        sources=[1],
        topic="Linearity",
        capability="explanation",
    )
    with connection() as conn:
        suite_id = learning.create_suite(
            conn,
            course_id,
            "Short answers",
            [question],
            (chunk,),
            {"by": "test"},
        )
        conn.commit()
    return suite_id


def test_a_written_miss_is_labelled_from_its_required_points(client, monkeypatch):
    course = make_course()
    chunk = add_chunk(course.course_id, "Linear maps preserve addition and scaling.")
    suite = _short_suite(course.course_id, chunk)
    monkeypatch.setattr(short_answer_judge, "judge", lambda *args: {})
    run = _submit(
        client, course.course_id, suite, ["It is a map."], confidence=["unsure"]
    )
    assert run.status_code == 200, run.text
    pattern = run.json()["misconceptions"][0]
    assert pattern["pattern"] == "incomplete_answer"
    assert "Preserves addition" in pattern["explanation"]
    assert pattern["label"] == "Covered only part of the required answer."
    view = client.get(f"/courses/{course.course_id}/learning").json()
    assert view["misconceptions"][0]["pattern"] == "incomplete_answer"
    assert view["misconceptions"][0]["count"] == 1
    # The label is diagnostic; the proficiency uses only the answer result.
    assert _target(client, course.course_id, "explanation")["proficiency"] == 0


def test_a_multiple_choice_miss_uses_the_model_label(client, monkeypatch):
    course = make_course()
    chunk = add_chunk(course.course_id, "Linear maps preserve addition and scaling.")
    suite = _suite(course.course_id, chunk)

    def generate(task, prompt, **kwargs):
        assert task == "artifact_generation"
        return provider.GenerationResult(
            json.dumps(
                {
                    "pattern": "term_confusion",
                    "explanation": (
                        "You may have confused linearity with preserving lengths."
                    ),
                }
            ),
            "fixture",
            10,
            10,
        )

    monkeypatch.setattr(provider, "generate", generate)
    run = _submit(client, course.course_id, suite, [1, 0])
    assert run.status_code == 200, run.text
    patterns = {item["pattern"] for item in run.json()["misconceptions"]}
    assert patterns == {"term_confusion"}
    assert all(
        item["label"] == "Conflated two terms or ideas."
        for item in run.json()["misconceptions"]
    )


def test_a_model_failure_falls_back_to_other(client, monkeypatch):
    course = make_course()
    chunk = add_chunk(course.course_id, "Linear maps preserve addition and scaling.")
    suite = _suite(course.course_id, chunk)

    def fail(*args, **kwargs):
        raise provider.ProviderUnavailableError("offline")

    monkeypatch.setattr(provider, "generate", fail)
    run = _submit(client, course.course_id, suite, [1, 0])
    assert run.status_code == 200, run.text
    assert {item["pattern"] for item in run.json()["misconceptions"]} == {"other"}
    assert run.json()["results"] == [False, False]
