"""Persistent flashcard review: queue, SM-2 scheduling, card identity,
quiz-to-cards, and the rule that review never moves capability scores."""

from __future__ import annotations

import pytest
from tests.factories import add_chunk, make_course
from tests.test_learning import _submit, _suite, _target

# Runs on both dialects: SQLite and the web edition's Postgres (phase 3).
pytestmark = pytest.mark.usefixtures("dialect")


def _deck(client, course_id, cards=None):
    response = client.post(
        f"/courses/{course_id}/artifacts",
        json={
            "kind": "flashcards",
            "title": "Review deck",
            "content": {
                "cards": cards
                or [
                    {
                        "front": "What is linearity?",
                        "back": "Preserves addition and scaling.",
                    },
                    {
                        "front": "What is a basis?",
                        "back": "A linearly independent spanning set.",
                    },
                ]
            },
        },
    )
    assert response.status_code == 201, response.text
    return response.json()


def test_new_cards_are_due_and_a_good_review_schedules_them(client):
    course = make_course()
    deck = _deck(client, course.course_id)
    queue = client.get(
        f"/courses/{course.course_id}/flashcards/{deck['artifact_id']}"
    ).json()
    assert queue["due_count"] == 2
    assert len(queue["cards"]) == 2
    assert all(card["is_new"] for card in queue["cards"])
    key = queue["cards"][0]["card_key"]

    reviewed = client.post(
        f"/courses/{course.course_id}/flashcards/{deck['artifact_id']}/review",
        json={"card_key": key, "rating": "good"},
    )
    assert reviewed.status_code == 200, reviewed.text
    state = reviewed.json()
    assert state["interval_days"] == 1
    assert state["repetitions"] == 1
    assert state["last_rating"] == "good"

    remaining = client.get(
        f"/courses/{course.course_id}/flashcards/{deck['artifact_id']}"
    ).json()
    assert remaining["due_count"] == 1
    reviewed_card = next(card for card in remaining["cards"] if card["card_key"] == key)
    assert reviewed_card["is_new"] is False
    assert reviewed_card["repetitions"] == 1


def test_again_resets_the_interval_and_counts_a_lapse(client):
    course = make_course()
    deck = _deck(client, course.course_id)
    key = client.get(
        f"/courses/{course.course_id}/flashcards/{deck['artifact_id']}"
    ).json()["cards"][0]["card_key"]
    url = f"/courses/{course.course_id}/flashcards/{deck['artifact_id']}/review"
    assert client.post(url, json={"card_key": key, "rating": "good"}).status_code == 200
    assert client.post(url, json={"card_key": key, "rating": "good"}).status_code == 200
    lapse = client.post(url, json={"card_key": key, "rating": "again"})
    assert lapse.status_code == 200
    state = lapse.json()
    assert state["interval_days"] == 1
    assert state["repetitions"] == 0
    assert state["lapses"] == 1


def test_reviews_do_not_change_capability_scores(client):
    course = make_course()
    chunk = add_chunk(course.course_id, "Linear maps preserve addition and scaling.")
    suite = _suite(course.course_id, chunk)
    assert _submit(client, course.course_id, suite, [0, 1]).status_code == 200
    before = _target(client, course.course_id, "recognition")["proficiency"]
    deck = _deck(client, course.course_id)
    key = client.get(
        f"/courses/{course.course_id}/flashcards/{deck['artifact_id']}"
    ).json()["cards"][0]["card_key"]
    assert (
        client.post(
            f"/courses/{course.course_id}/flashcards/{deck['artifact_id']}/review",
            json={"card_key": key, "rating": "easy"},
        ).status_code
        == 200
    )
    assert _target(client, course.course_id, "recognition")["proficiency"] == before


def test_due_count_covers_new_and_due_cards(client):
    course = make_course()
    deck = _deck(client, course.course_id)
    assert client.get(f"/courses/{course.course_id}/flashcards/due").json() == {
        "due_count": 2
    }
    key = client.get(
        f"/courses/{course.course_id}/flashcards/{deck['artifact_id']}"
    ).json()["cards"][0]["card_key"]
    client.post(
        f"/courses/{course.course_id}/flashcards/{deck['artifact_id']}/review",
        json={"card_key": key, "rating": "good"},
    )
    assert client.get(f"/courses/{course.course_id}/flashcards/due").json() == {
        "due_count": 1
    }


def test_missed_questions_become_a_deck_once(client):
    course = make_course()
    chunk = add_chunk(course.course_id, "Linear maps preserve addition and scaling.")
    suite = _suite(course.course_id, chunk)
    run = _submit(client, course.course_id, suite, [1, 0])
    assert run.status_code == 200
    run_id = run.json()["run_id"]
    created = client.post(
        f"/courses/{course.course_id}/practice/runs/{run_id}/flashcards"
    )
    assert created.status_code == 201, created.text
    artifact = created.json()
    assert artifact["kind"] == "flashcards"
    assert len(artifact["content"]["cards"]) == 2
    assert artifact["sources"] == [str(chunk)]
    assert artifact["content"]["cards"][0]["sources"] == [1]
    # Repeating the action must not duplicate the deck.
    again = client.post(
        f"/courses/{course.course_id}/practice/runs/{run_id}/flashcards"
    )
    assert again.status_code == 422
    assert "already" in again.text
