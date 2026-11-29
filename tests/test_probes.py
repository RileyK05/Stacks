"""Cold probes: target selection, verified generation, no-help enforcement,
confidence requirement, completion, and resume/new behavior."""

from __future__ import annotations

import json

import pytest
from src.backend.common import provider
from tests.factories import add_chunk, make_course
from tests.test_learning import _submit, _suite

# Runs on both dialects: SQLite and the web edition's Postgres (phase 3).
pytestmark = pytest.mark.usefixtures("dialect")


def _quiz_json() -> str:
    capabilities = [
        "recognition",
        "explanation",
        "application",
        "counterexample",
        "transfer",
    ]
    answers = [
        "They preserve addition and scaling",
        "They preserve scalar multiplication",
        "They preserve linear combinations",
        "They preserve the zero vector",
        "They preserve sums of vectors",
    ]
    questions = [
        {
            "format": "multiple_choice",
            "prompt": f"Which statement about linear maps is correct? Case {index + 1}",
            "topic": "Linearity",
            "capability": capability,
            "options": [
                answers[index],
                "They preserve lengths only",
                "They are always invertible",
            ],
            "answer": 0,
            "explanation": f"Linear maps have the property: {answers[index]}.",
            "sources": [1],
        }
        for index, capability in enumerate(capabilities)
    ]
    return json.dumps(
        {
            "reply": "Here is a diagnostic quiz.",
            "item": {"type": "quiz", "title": "Cold probe", "questions": questions},
        }
    )


def _stub_generation(monkeypatch) -> list[str]:
    calls: list[str] = []

    def generate(task, prompt, **kwargs):
        calls.append(task)
        return provider.GenerationResult(_quiz_json(), "fixture", 10, 10)

    monkeypatch.setattr(provider, "generate", generate)
    return calls


def _course_with_targets():
    course = make_course()
    chunk = add_chunk(
        course.course_id, "Linear maps preserve addition and scalar multiplication."
    )
    _suite(course.course_id, chunk)
    return course, chunk


def test_start_resume_submit_and_complete_a_probe(client, monkeypatch):
    course, _chunk = _course_with_targets()
    calls = _stub_generation(monkeypatch)
    started = client.post(f"/courses/{course.course_id}/probes")
    assert started.status_code == 200, started.text
    state = started.json()
    assert state["probe"]["status"] == "ready"
    assert state["probe"]["targets"]
    assert len(state["suite"]["questions"]) == 5
    assert state["suite"]["origin"]["kind"] == "cold_probe"
    assert calls == ["artifact_generation"]

    resumed = client.post(f"/courses/{course.course_id}/probes")
    assert resumed.status_code == 200
    assert resumed.json()["probe"]["probe_id"] == state["probe"]["probe_id"]

    suite_id = state["suite"]["suite_id"]
    run = _submit(
        client,
        course.course_id,
        suite_id,
        [0, 0, 0, 0, 0],
        confidence=["unsure", "confident", "guess", "unsure", "confident"],
    )
    assert run.status_code == 200, run.text
    assert run.json()["confidence"] == [
        "unsure",
        "confident",
        "guess",
        "unsure",
        "confident",
    ]

    latest = client.get(f"/courses/{course.course_id}/probes/latest").json()
    assert latest["probe"]["status"] == "completed"
    assert latest["probe"]["run_id"] == run.json()["run_id"]
    assert latest["latest_run"]["run_id"] == run.json()["run_id"]


def test_a_probe_requires_confidence_and_refuses_help(client, monkeypatch):
    course, _chunk = _course_with_targets()
    _stub_generation(monkeypatch)
    state = client.post(f"/courses/{course.course_id}/probes").json()
    suite_id = state["suite"]["suite_id"]

    missing = _submit(client, course.course_id, suite_id, [0, 0, 0, 0, 0])
    assert missing.status_code == 422
    assert "confidence" in missing.text

    partial = _submit(
        client,
        course.course_id,
        suite_id,
        [0, 0, 0, 0, 0],
        confidence=["unsure", None, "guess", "unsure", "confident"],
    )
    assert partial.status_code == 422

    help_response = client.post(
        f"/courses/{course.course_id}/practice/{suite_id}/questions/0/help",
        json={"run_id": state["suite"]["suite_id"], "kind": "hint"},
    )
    assert help_response.status_code == 422
    assert "hint" in help_response.text


def test_an_unmeasured_course_still_gets_a_target_snapshot(client, monkeypatch):
    course = make_course()
    add_chunk(course.course_id, "Linear maps preserve addition and scaling.")
    _stub_generation(monkeypatch)
    # No suite means no topics yet: the probe reports that instead of
    # generating an ungrounded quiz.
    started = client.post(f"/courses/{course.course_id}/probes")
    assert started.status_code == 422
    assert "no topics" in started.text
