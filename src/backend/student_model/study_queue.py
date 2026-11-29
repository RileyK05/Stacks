"""What to study next, deterministically.

The queue is a read-only ranker over things Stacks already knows: open
deadlines, weak or unmeasured capabilities, confident misses, missing
syllabus readings, and open experiments. It never calls a model and never
writes. Every item carries the reason it is there, so the student can
disagree with the ranking without having to trust an opaque score.
"""

from __future__ import annotations

from datetime import date, timedelta
from uuid import UUID

from src.backend.common import assessments as assessment_repo
from src.backend.common import discovery_repo
from src.backend.common.db import Connection
from src.backend.common.schemas.assessments import UpcomingAssessment
from src.backend.common.schemas.learning import TargetMemory
from src.backend.common.schemas.study import StudyAction, StudyQueue, StudyQueueItem
from src.backend.student_model import flashcards, inspection
from src.backend.tutor import syllabus


def _kind_factor(kind: str) -> float:
    return {
        "exam": 1.5,
        "final": 1.5,
        "midterm": 1.4,
        "quiz": 0.9,
        "assignment": 1.0,
        "paper": 1.1,
        "project": 1.1,
    }.get(kind, 0.8)


def _assessment_item(
    entry: UpcomingAssessment, today: date
) -> tuple[StudyQueueItem, float]:
    due = entry.due_date or today
    days = max((due - today).days, 1)
    weight = entry.weight if entry.weight is not None else 10.0
    score = min(1.6, weight * _kind_factor(entry.kind) / (10 * days))
    return (
        StudyQueueItem(
            kind="assessment",
            course_id=entry.course_id,
            course_name=entry.course_name,
            title=f"Prepare for {entry.title}",
            reason=(
                f"{entry.kind.replace('_', ' ').title()} in {days} day"
                f"{'s' if days != 1 else ''}"
                + (f" · {weight:.0f}% of the grade" if entry.weight is not None else "")
            ),
            action=StudyAction(
                label="Open assessments",
                href=f"/courses/{entry.course_id}?tab=assessments",
            ),
            due_date=entry.due_date,
        ),
        score,
    )


def _target_items(
    conn: Connection,
    course_id: UUID,
    course_name: str,
    today: date,
    *,
    stale_days: int = 14,
) -> list[tuple[StudyQueueItem, float]]:
    targets = inspection.targets(conn, course_id)
    if not targets:
        return []
    calibration = {
        (cell.topic.casefold(), cell.capability): cell
        for cell in inspection.calibration(conn, course_id)
    }
    grouped: dict[str, list[TargetMemory]] = {}
    for target in targets:
        grouped.setdefault(target.topic.casefold(), []).append(target)
    items: list[tuple[StudyQueueItem, float]] = []
    for group in grouped.values():
        topic = group[0].topic
        weak = [
            target
            for target in group
            if target.proficiency is not None and target.proficiency < 75
        ]
        if weak:
            target = min(
                weak,
                key=lambda item: (
                    item.proficiency,
                    -(
                        calibration[(topic.casefold(), item.capability)].confident_wrong
                        if (topic.casefold(), item.capability) in calibration
                        else 0
                    ),
                    item.capability,
                ),
            )
            cell = calibration.get((topic.casefold(), target.capability))
            miss = cell.confident_wrong if cell is not None else 0
            score = 0.45 + (100 - (target.proficiency or 0)) / 100 * 0.5
            score += min(miss, 3) * 0.15
            reason = f"Weakest: {target.capability} {target.proficiency}/100"
            if miss:
                reason += f" · {miss} confident miss{'es' if miss != 1 else ''}"
            items.append(
                (
                    StudyQueueItem(
                        kind="review",
                        course_id=course_id,
                        course_name=course_name,
                        title=f"Review {topic}",
                        reason=reason,
                        action=StudyAction(
                            label="Review missed points",
                            href=f"/courses/{course_id}?tab=memory",
                        ),
                    ),
                    score,
                )
            )
            continue
        unmeasured = [target for target in group if target.proficiency is None]
        if unmeasured:
            items.append(
                (
                    StudyQueueItem(
                        kind="probe",
                        course_id=course_id,
                        course_name=course_name,
                        title=f"Check {topic}",
                        reason=(
                            f"{len(unmeasured)} capabilit"
                            f"{'y' if len(unmeasured) == 1 else 'ies'} not checked yet"
                        ),
                        action=StudyAction(
                            label="Start a cold probe",
                            href=f"/courses/{course_id}/probe",
                        ),
                    ),
                    0.55,
                )
            )
            continue
        stale = [
            target
            for target in group
            if target.last_checked is None
            or (today - target.last_checked.date()).days >= stale_days
        ]
        if stale:
            items.append(
                (
                    StudyQueueItem(
                        kind="probe",
                        course_id=course_id,
                        course_name=course_name,
                        title=f"Refresh {topic}",
                        reason="Not checked in the last two weeks",
                        action=StudyAction(
                            label="Start a cold probe",
                            href=f"/courses/{course_id}/probe",
                        ),
                    ),
                    0.4,
                )
            )
    return items


def _flashcard_items(
    conn: Connection, course_id: UUID, course_name: str
) -> list[tuple[StudyQueueItem, float]]:
    due = flashcards.due_count(conn, course_id)
    if due <= 0:
        return []
    return [
        (
            StudyQueueItem(
                kind="flashcards",
                course_id=course_id,
                course_name=course_name,
                title=f"Review {due} flashcard{'s' if due != 1 else ''}",
                reason="Spaced review keeps these cards from fading",
                action=StudyAction(
                    label="Open flashcards",
                    href=f"/courses/{course_id}?tab=artifacts",
                ),
            ),
            0.5,
        )
    ]


def _reading_items(
    conn: Connection, course_id: UUID, course_name: str
) -> list[tuple[StudyQueueItem, float]]:
    items: list[tuple[StudyQueueItem, float]] = []
    for week in syllabus.course_schedule(conn, course_id):
        for reading in week.readings:
            if reading.status == "missing":
                items.append(
                    (
                        StudyQueueItem(
                            kind="reading",
                            course_id=course_id,
                            course_name=course_name,
                            title=f"Add reading: {reading.label()}",
                            reason=(
                                f"Week {week.number} assigns this reading; "
                                "it is not uploaded"
                            ),
                            action=StudyAction(
                                label="Open sources",
                                href=f"/courses/{course_id}?tab=sources",
                            ),
                        ),
                        0.72,
                    )
                )
            elif reading.status == "partial":
                items.append(
                    (
                        StudyQueueItem(
                            kind="reading",
                            course_id=course_id,
                            course_name=course_name,
                            title=f"Complete reading: {reading.label()}",
                            reason=f"Week {week.number}: you have {reading.have}",
                            action=StudyAction(
                                label="Open sources",
                                href=f"/courses/{course_id}?tab=sources",
                            ),
                        ),
                        0.58,
                    )
                )
    return items


def _experiment_items(
    conn: Connection, course_id: UUID, course_name: str
) -> list[tuple[StudyQueueItem, float]]:
    items: list[tuple[StudyQueueItem, float]] = []
    for experiment in inspection.experiments(conn, course_id):
        if experiment.status not in ("proposed", "cooldown"):
            continue
        items.append(
            (
                StudyQueueItem(
                    kind="experiment",
                    course_id=course_id,
                    course_name=course_name,
                    title=f"Check: {experiment.topic}",
                    reason=experiment.proposed_check,
                    action=StudyAction(
                        label="Open memory",
                        href=f"/courses/{course_id}?tab=memory",
                    ),
                ),
                0.35,
            )
        )
    return items


def build(
    conn: Connection,
    today: date,
    *,
    days: int = 7,
    limit: int = 6,
    course_id: UUID | None = None,
) -> StudyQueue:
    courses = [
        course
        for course in discovery_repo.courses(conn, today)
        if course_id is None or course["course_id"] == course_id
    ]
    names = {course["course_id"]: course["name"] for course in courses}
    items: list[tuple[StudyQueueItem, float]] = []

    upcoming = assessment_repo.upcoming(conn, today, today + timedelta(days=days - 1))
    for entry in upcoming:
        if entry.course_id not in names:
            continue
        items.append(_assessment_item(entry, today))

    for course in courses:
        cid = course["course_id"]
        name = course["name"]
        items.extend(_target_items(conn, cid, name, today))
        items.extend(_reading_items(conn, cid, name))
        items.extend(_experiment_items(conn, cid, name))
        items.extend(_flashcard_items(conn, cid, name))

    # One item per meaningful action; a course can propose the same target
    # through an experiment and a weak score, so keep the strongest.
    best: dict[tuple[UUID, str, str], tuple[float, StudyQueueItem]] = {}
    for item, score in items:
        key = (item.course_id, item.kind, item.title.casefold())
        current = best.get(key)
        if current is None or score > current[0]:
            best[key] = (score, item)
    ordered = sorted(
        best.values(),
        key=lambda pair: (
            -pair[0],
            pair[1].due_date.isoformat() if pair[1].due_date else "9999-99-99",
            pair[1].course_name.casefold(),
            pair[1].title.casefold(),
        ),
    )
    return StudyQueue(
        generated_for=today,
        days=days,
        items=[item for _, item in ordered[:limit]],
    )
