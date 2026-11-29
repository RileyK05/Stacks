"""Persistent flashcard review state.

Scheduling is SM-2: simple, inspectable, and independent of capability
scores. A card's identity is its stored id, or a fingerprint of its text for
decks saved before ids existed. A card with no review row is new.
"""

from __future__ import annotations

import hashlib
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any
from uuid import UUID

from src.backend.artifacts import content as artifact_content
from src.backend.common import artifacts_repo
from src.backend.common.db import Connection, utc_now
from src.backend.common.learning_config import load_learning_policy
from src.backend.common.queries import get
from src.backend.common.schemas.flashcards import (
    FlashcardCardView,
    FlashcardQueue,
    FlashcardRating,
    FlashcardStateView,
)
from src.backend.student_model import inspection, learning


@dataclass(frozen=True)
class ReviewState:
    due_at: datetime
    interval_days: float
    ease: float
    repetitions: int
    lapses: int


def card_key(card: dict[str, Any]) -> str:
    card_id = card.get("id")
    if card_id:
        return str(card_id)
    text = f"{card.get('front', '')}\x00{card.get('back', '')}"
    return "f:" + hashlib.sha256(text.encode()).hexdigest()[:24]


def _cards(artifact: artifacts_repo.Artifact) -> list[dict[str, Any]]:
    raw = artifact.content.get("cards")
    return (
        [card for card in raw if isinstance(card, dict)]
        if isinstance(raw, list)
        else []
    )


def _load_deck(
    conn: Connection, course_id: UUID, artifact_id: UUID
) -> artifacts_repo.Artifact:
    artifact = artifacts_repo.load(conn, course_id, artifact_id)
    if artifact is None or artifact.kind != "flashcards":
        raise LookupError("flashcards not found")
    return artifact


def _state(row: dict[str, Any] | None) -> ReviewState | None:
    if row is None:
        return None
    return ReviewState(
        due_at=row["due_at"],
        interval_days=float(row["interval_days"]),
        ease=float(row["ease"]),
        repetitions=int(row["repetitions"]),
        lapses=int(row["lapses"]),
    )


def _schedule(
    state: ReviewState, rating: FlashcardRating, now: datetime
) -> ReviewState:
    policy = load_learning_policy().flashcards
    ease = state.ease
    interval = state.interval_days
    repetitions = state.repetitions
    lapses = state.lapses
    if rating == "again":
        repetitions = 0
        lapses += 1
        interval = 1.0
        ease = max(1.3, ease - 0.2)
    elif rating == "hard":
        interval = 1.0 if repetitions == 0 else max(1.0, interval * 1.2)
        repetitions += 1
        ease = max(1.3, ease - 0.15)
    elif rating == "good":
        if repetitions == 0:
            interval = 1.0
        elif repetitions == 1:
            interval = 6.0
        else:
            interval = max(1.0, interval * ease)
        repetitions += 1
    else:
        if repetitions == 0:
            interval = 2.0
        elif repetitions == 1:
            interval = 8.0
        else:
            interval = max(1.0, interval * ease * 1.3)
        repetitions += 1
        ease = min(3.0, ease + 0.15)
    interval = min(interval, float(policy.max_interval_days))
    return ReviewState(
        due_at=now + timedelta(days=interval),
        interval_days=interval,
        ease=ease,
        repetitions=repetitions,
        lapses=lapses,
    )


def queue(conn: Connection, course_id: UUID, artifact_id: UUID) -> FlashcardQueue:
    artifact = _load_deck(conn, course_id, artifact_id)
    states = {
        row["card_key"]: row
        for row in conn.execute(
            get("flashcards", "for_artifact"),
            {"course_id": course_id, "artifact_id": artifact_id},
        ).fetchall()
    }
    now = utc_now()
    entries: list[tuple[FlashcardCardView, int]] = []
    for index, card in enumerate(_cards(artifact)):
        key = card_key(card)
        saved = _state(states.get(key))
        due_at = saved.due_at if saved is not None else now
        entries.append(
            (
                FlashcardCardView(
                    card_key=key,
                    front=str(card.get("front", "")),
                    back=str(card.get("back", "")),
                    sources=[int(n) for n in card.get("sources", [])],
                    due_at=due_at,
                    is_new=saved is None,
                    interval_days=saved.interval_days if saved is not None else 0,
                    repetitions=saved.repetitions if saved is not None else 0,
                    lapses=saved.lapses if saved is not None else 0,
                    ease=saved.ease if saved is not None else 2.5,
                ),
                index,
            )
        )
    entries.sort(key=lambda entry: (entry[0].due_at > now, entry[0].due_at, entry[1]))
    cards = [card for card, _ in entries]
    due_count = sum(1 for card in cards if card.due_at <= now)
    return FlashcardQueue(
        artifact_id=artifact_id,
        title=artifact.title,
        due_count=due_count,
        cards=cards,
    )


def review(
    conn: Connection,
    course_id: UUID,
    artifact_id: UUID,
    key: str,
    rating: FlashcardRating,
) -> FlashcardStateView:
    artifact = _load_deck(conn, course_id, artifact_id)
    if not any(card_key(card) == key for card in _cards(artifact)):
        raise LookupError("flashcard not found")
    row = next(
        (
            row
            for row in conn.execute(
                get("flashcards", "for_artifact"),
                {"course_id": course_id, "artifact_id": artifact_id},
            ).fetchall()
            if row["card_key"] == key
        ),
        None,
    )
    current = _state(row)
    now = utc_now()
    if current is None:
        policy = load_learning_policy().flashcards
        current = ReviewState(
            due_at=now,
            interval_days=0,
            ease=policy.initial_ease,
            repetitions=0,
            lapses=0,
        )
    updated = _schedule(current, rating, now)
    rating_index = {"again": 0, "hard": 1, "good": 2, "easy": 3}[rating]
    conn.execute(
        get("flashcards", "upsert"),
        {
            "artifact_id": artifact_id,
            "course_id": course_id,
            "card_key": key,
            "due_at": updated.due_at,
            "interval_days": updated.interval_days,
            "ease": updated.ease,
            "repetitions": updated.repetitions,
            "lapses": updated.lapses,
            "last_rating": rating_index,
            "last_reviewed_at": now,
        },
    )
    return FlashcardStateView(
        card_key=key,
        due_at=updated.due_at,
        interval_days=updated.interval_days,
        repetitions=updated.repetitions,
        lapses=updated.lapses,
        ease=updated.ease,
        last_rating=rating,
    )


def due_count(conn: Connection, course_id: UUID) -> int:
    """New and due cards across every flashcard deck in the course."""
    now = utc_now()
    states = {
        (row["artifact_id"], row["card_key"]): row
        for row in conn.execute(
            get("flashcards", "for_course"), {"course_id": course_id}
        ).fetchall()
    }
    total = 0
    summaries = conn.execute(
        "SELECT artifact_id FROM artifacts "
        "WHERE course_id = :course_id AND kind = 'flashcards'",
        {"course_id": course_id},
    ).fetchall()
    for summary in summaries:
        artifact = artifacts_repo.load(conn, course_id, summary["artifact_id"])
        if artifact is None:
            continue
        for card in _cards(artifact):
            row = states.get((artifact.artifact_id, card_key(card)))
            if row is None or row["due_at"] <= now:
                total += 1
    return total


def deck_from_run(
    conn: Connection, course_id: UUID, run_id: UUID
) -> tuple[dict[str, object], tuple[UUID, ...], int]:
    """Build a flashcards artifact from the questions the run missed."""
    records = inspection.rows(conn, "run", course_id=course_id, run_id=run_id)
    if not records:
        raise LookupError("test session not found")
    run = learning.run_view(conn, records[0])
    suite = learning.suite(conn, course_id, run.suite_id)
    existing: set[tuple[str, str]] = set()
    summaries = conn.execute(
        "SELECT artifact_id FROM artifacts "
        "WHERE course_id = :course_id AND kind = 'flashcards'",
        {"course_id": course_id},
    ).fetchall()
    for summary in summaries:
        prior = artifacts_repo.load(conn, course_id, summary["artifact_id"])
        if prior is None:
            continue
        for card in _cards(prior):
            existing.add(
                (
                    " ".join(str(card.get("front", "")).casefold().split()),
                    " ".join(str(card.get("back", "")).casefold().split()),
                )
            )
    source_ids: list[UUID] = []
    cards: list[dict[str, object]] = []
    for index, question in enumerate(suite.questions):
        if run.results[index] is not False:
            continue
        if question.format == "short_answer":
            back = question.expected
            if question.points:
                back += "\n\nRequired points: " + "; ".join(question.points)
        else:
            key = run.correct_answers[index]
            correct = (
                question.options[key]
                if key is not None and 0 <= key < len(question.options)
                else ""
            )
            back = correct
            if question.explanation:
                back += "\n\n" + question.explanation
        front = question.prompt
        if (
            " ".join(front.casefold().split()),
            " ".join(back.casefold().split()),
        ) in existing:
            continue
        numbers: list[int] = []
        for number in question.sources:
            if not 1 <= number <= len(suite.evidence):
                continue
            chunk_id = UUID(str(suite.evidence[number - 1].get("chunk_id")))
            if chunk_id not in source_ids:
                source_ids.append(chunk_id)
            numbers.append(source_ids.index(chunk_id) + 1)
        cards.append({"front": front, "back": back, "sources": numbers})
    if not cards:
        raise ValueError("all missed questions are already in a flashcard deck")
    content = artifact_content.validate_content("flashcards", {"cards": cards})
    return content, tuple(source_ids), len(cards)
