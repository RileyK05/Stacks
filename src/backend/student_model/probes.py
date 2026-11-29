"""Cold probes: a short, no-help diagnostic quiz drawn from weak or
unmeasured targets.

Generation goes through the same verified quiz path as the tutor
(`tutor.compose` + workspace extraction), so a probe cannot contain a
question the normal practice pipeline would reject. The target snapshot is
stored with the probe; the questions themselves keep their own topic and
capability, and the results are grouped from those observations.
"""

from __future__ import annotations

import json
from collections.abc import Iterable
from dataclasses import dataclass
from uuid import UUID, uuid4

from src.backend.common import provider
from src.backend.common.db import Connection, utc_now
from src.backend.common.learning_config import load_learning_policy
from src.backend.common.providers import ProviderChoice
from src.backend.common.queries import get
from src.backend.common.schemas.learning import (
    PracticeQuestion,
    PracticeSuite,
    TargetMemory,
)
from src.backend.common.schemas.probes import ProbeState, ProbeTarget, ProbeView
from src.backend.retrieval import funnel
from src.backend.retrieval.config import load_retrieval_policy
from src.backend.student_model import inspection, learning
from src.backend.tutor.compose import compose_answer
from src.backend.tutor.workspace import WorkspaceQuiz, extract_workspace_items


class ProbeError(RuntimeError):
    """The course cannot produce a usable probe right now."""


@dataclass(frozen=True)
class ProbePlan:
    targets: tuple[ProbeTarget, ...]
    candidates: tuple[funnel.Candidate, ...]
    question: str


@dataclass(frozen=True)
class ProbeDraft:
    questions: list[PracticeQuestion]
    chunk_ids: tuple[UUID, ...]


def _reason(target: TargetMemory, *, stale_days: int) -> str:
    if target.proficiency is None:
        return "Not checked yet"
    if target.proficiency < load_learning_policy().practice.weak_below:
        return f"Weak: {target.proficiency}/100"
    checked = target.last_checked
    if checked is not None and (utc_now() - checked).days >= stale_days:
        return f"Last checked {(utc_now() - checked).days} days ago"
    return "Maintenance check"


def _choose_targets(conn: Connection, course_id: UUID) -> tuple[ProbeTarget, ...]:
    policy = load_learning_policy()
    candidates = inspection.targets(conn, course_id)
    if not candidates:
        raise ProbeError(
            "this course has no topics to probe yet; add material and practice first"
        )
    now = utc_now()
    stale = now.timestamp() - policy.probes.stale_days * 86400

    def rank(target: TargetMemory) -> tuple[int, float, float, str]:
        weak = target.proficiency if target.proficiency is not None else -1
        checked = target.last_checked.timestamp() if target.last_checked else 0.0
        # Unmeasured first, then weak, then stale, then maintenance.
        bucket = 0 if target.proficiency is None else 1 if weak < 70 else 2
        stale_bucket = 0 if checked < stale else 1
        return (bucket, stale_bucket, weak, target.topic.casefold())

    ordered = sorted(candidates, key=rank)
    chosen: list[ProbeTarget] = []
    seen: set[tuple[str, str]] = set()
    for target in ordered:
        key = (target.topic.casefold(), target.capability)
        if key in seen:
            continue
        seen.add(key)
        chosen.append(
            ProbeTarget(
                topic=target.topic,
                capability=target.capability,
                reason=_reason(target, stale_days=policy.probes.stale_days),
            )
        )
        if len(chosen) >= policy.probes.question_count:
            break
    return tuple(chosen)


def _candidates(
    conn: Connection, course_id: UUID, targets: Iterable[ProbeTarget]
) -> tuple[funnel.Candidate, ...]:
    policy = load_learning_policy()
    retrieval = load_retrieval_policy()
    found: dict[UUID, funnel.Candidate] = {}
    for target in targets:
        result = funnel.retrieve(conn, course_id, target.topic, retrieval)
        for candidate in result.candidates:
            found.setdefault(candidate.chunk_id, candidate)
        if not result.candidates:
            spread = funnel.overview(conn, course_id, 3, query=target.topic).candidates
            for candidate in spread:
                found.setdefault(candidate.chunk_id, candidate)
        if len(found) >= policy.probes.candidate_limit:
            break
    return tuple(list(found.values())[: policy.probes.candidate_limit])


def plan(conn: Connection, course_id: UUID) -> ProbePlan:
    policy = load_learning_policy()
    targets = _choose_targets(conn, course_id)
    candidates = _candidates(conn, course_id, targets)
    if not candidates:
        raise ProbeError("this course has no searchable passages to build a probe from")
    topics = "; ".join(f"{target.topic} ({target.capability})" for target in targets)
    question = (
        f"Create a {policy.probes.question_count}-question diagnostic quiz on "
        f"these targets: {topics}. Use only the numbered course material."
    )
    return ProbePlan(targets=targets, candidates=candidates, question=question)


def draft(
    plan: ProbePlan,
    *,
    course_id: UUID,
    choice: ProviderChoice | None = None,
) -> ProbeDraft:
    """Ask the tutor model for the quiz, then keep only usable questions."""

    def generate(
        task: str, prompt: str, *, response_schema: dict[str, object] | None = None
    ) -> str:
        return provider.generate(
            task,
            prompt,
            course_id=course_id,
            response_schema=response_schema,
            choice=choice,
        ).text

    composed = compose_answer(
        plan.question,
        plan.candidates,
        generate,
        on_schema_rejected=lambda err: isinstance(
            err, provider.ProviderRequestRejectedError
        ),
    )
    extracted = extract_workspace_items(composed.text, len(composed.candidates))
    quiz = next(
        (item for item in extracted.items if isinstance(item, WorkspaceQuiz)), None
    )
    if quiz is None:
        raise ProbeError("the model did not return a usable probe quiz")
    questions: list[PracticeQuestion] = []
    for question in quiz.questions:
        try:
            questions.append(
                PracticeQuestion.model_validate(question.model_dump(exclude_none=True))
            )
        except ValueError:
            continue
        if len(questions) >= load_learning_policy().probes.question_count:
            break
    minimum = load_learning_policy().probes.minimum_questions
    if len(questions) < minimum:
        raise ProbeError(
            "the model could not build enough trustworthy probe questions; "
            "try again or add more course material"
        )
    return ProbeDraft(
        questions=questions,
        chunk_ids=tuple(candidate.chunk_id for candidate in composed.candidates),
    )


def save(
    conn: Connection,
    course_id: UUID,
    plan: ProbePlan,
    draft: ProbeDraft,
) -> tuple[UUID, UUID]:
    """Insert the suite and the probe session, returning (probe_id, suite_id)."""
    suite_id = learning.create_suite(
        conn,
        course_id,
        "Cold probe",
        draft.questions,
        draft.chunk_ids,
        {
            "kind": "cold_probe",
            "targets": [target.model_dump() for target in plan.targets],
        },
    )
    probe_id = uuid4()
    conn.execute(
        get("probes", "create"),
        {
            "probe_id": probe_id,
            "course_id": course_id,
            "suite_id": suite_id,
            "targets": _json([target.model_dump() for target in plan.targets]),
        },
    )
    return probe_id, suite_id


def _json(value: object) -> str:
    return json.dumps(value, ensure_ascii=False)


def _view(row: dict[str, object]) -> ProbeView:
    return ProbeView.model_validate(row)


def state(
    conn: Connection, course_id: UUID, probe_id: UUID | None = None
) -> ProbeState | None:
    row = (
        conn.execute(
            get("probes", "get"),
            {"course_id": course_id, "probe_id": probe_id},
        ).fetchone()
        if probe_id is not None
        else conn.execute(get("probes", "latest"), {"course_id": course_id}).fetchone()
    )
    if row is None:
        return None
    suite = learning.suite(conn, course_id, row["suite_id"])
    run = None
    if row["run_id"] is not None:
        records = inspection.rows(
            conn, "run", course_id=course_id, run_id=row["run_id"]
        )
        if records:
            run = learning.run_view(conn, records[0])
    return ProbeState(probe=_view(row), suite=suite, latest_run=run)


def open_probe(conn: Connection, course_id: UUID) -> ProbeState | None:
    row = conn.execute(get("probes", "open"), {"course_id": course_id}).fetchone()
    if row is None:
        return None
    return state(conn, course_id, row["probe_id"])


def complete(conn: Connection, course_id: UUID, suite_id: UUID, run_id: UUID) -> None:
    row = conn.execute(get("probes", "open"), {"course_id": course_id}).fetchone()
    if row is None or row["suite_id"] != suite_id:
        return
    conn.execute(
        get("probes", "complete"),
        {
            "course_id": course_id,
            "probe_id": row["probe_id"],
            "run_id": run_id,
        },
    )


def is_probe_suite(suite: PracticeSuite) -> bool:
    return suite.origin.get("kind") == "cold_probe"
