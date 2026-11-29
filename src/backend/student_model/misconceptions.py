"""Label why an answer was wrong, in a small stable vocabulary.

Short-answer misses are deterministic: the required points the matcher did
not see are the pattern. Multiple-choice misses ask the model for one of the
configured patterns; when no provider is available, or the per-attempt cap
is reached, the answer is stored as ``other`` rather than guessed. The
labels are diagnostic and never change a capability score.
"""

from __future__ import annotations

import json
import logging
from dataclasses import dataclass
from typing import Any
from uuid import UUID, uuid4

from src.backend.common import provider
from src.backend.common.db import connection
from src.backend.common.learning_config import load_learning_policy
from src.backend.common.prompt_registry import (
    grounded_prompt,
    load_prompt,
    load_prompt_policy,
)
from src.backend.common.queries import get
from src.backend.common.schemas.learning import (
    PracticeQuestion,
    PracticeRun,
    PracticeSuite,
    RunMisconception,
)

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class Draft:
    question_index: int
    pattern: str
    explanation: str


def _label(pattern: str) -> str:
    labels = load_learning_policy().misconceptions.labels
    return labels.get(pattern, pattern.replace("_", " "))


def _patterns_text() -> str:
    labels = load_learning_policy().misconceptions.labels
    return "\n".join(f"- {pattern}: {label}" for pattern, label in labels.items())


def _schema() -> dict[str, Any]:
    patterns = sorted(load_learning_policy().misconceptions.labels)
    return {
        "type": "object",
        "additionalProperties": False,
        "required": ["pattern", "explanation"],
        "properties": {
            "pattern": {"type": "string", "enum": patterns},
            "explanation": {"type": "string", "minLength": 1, "maxLength": 300},
        },
    }


def _model_label(
    course_id: UUID,
    question: PracticeQuestion,
    run: PracticeRun,
    index: int,
) -> Draft | None:
    options = question.options
    selected = run.answers[index]
    correct = run.correct_answers[index]
    picked = (
        options[selected]
        if type(selected) is int and 0 <= selected < len(options)
        else "(no option)"
    )
    key = (
        options[correct]
        if correct is not None and 0 <= correct < len(options)
        else "(not available)"
    )
    material = (
        f"Question: {question.prompt}\n"
        f"Student chose: {picked}\n"
        f"Correct answer: {key}\n"
        f"Question explanation: {question.explanation or '(none)'}"
    )
    instruction = (
        load_prompt("misconception_label")
        + "\n\nAvailable patterns:\n"
        + _patterns_text()
    )
    try:
        result = provider.generate(
            "artifact_generation",
            grounded_prompt(instruction, material),
            course_id=course_id,
            response_schema=_schema(),
        )
        parsed = json.loads(result.text)
        pattern = str(parsed.get("pattern", ""))
        explanation = " ".join(str(parsed.get("explanation", "")).split())
        if (
            pattern in load_learning_policy().misconceptions.labels
            and explanation
            and len(explanation) <= 300
        ):
            return Draft(index, pattern, explanation)
    except Exception:  # noqa: BLE001 - diagnostic best effort
        logger.warning("misconception label failed", exc_info=True)
    return None


def classify(course_id: UUID, run: PracticeRun, suite: PracticeSuite) -> list[Draft]:
    policy = load_learning_policy().misconceptions
    drafts: list[Draft] = []
    modeled = 0
    for index, question in enumerate(suite.questions):
        if run.results[index] is not False:
            continue
        if question.format == "short_answer":
            missed = run.missed_points[index] if index < len(run.missed_points) else []
            explanation = (
                "Missing required point"
                + ("s: " if len(missed) != 1 else ": ")
                + "; ".join(missed)
                if missed
                else "The answer did not cover the required points."
            )
            drafts.append(Draft(index, "incomplete_answer", explanation[:300]))
            continue
        if policy.model_assisted and modeled < policy.max_model_labels:
            modeled += 1
            labeled = _model_label(course_id, question, run, index)
            if labeled is not None:
                drafts.append(labeled)
                continue
        drafts.append(
            Draft(
                index,
                "other",
                "The selected option conflicts with the answer key; "
                "the exact pattern was not classified.",
            )
        )
    return drafts


def store(
    conn: Any,
    course_id: UUID,
    run: PracticeRun,
    drafts: list[Draft],
) -> None:
    prompt_version = load_prompt_policy().prompts_config_version
    for draft in drafts:
        observation = conn.execute(
            get("learning", "observation_for_run"),
            {"run_ref": run.run_id, "question_index": draft.question_index},
        ).fetchone()
        if observation is None:
            continue
        conn.execute(
            get("misconceptions", "create"),
            {
                "misconception_id": uuid4(),
                "observation_id": observation["observation_id"],
                "course_id": course_id,
                "pattern": draft.pattern,
                "explanation": draft.explanation,
                "evidence": json.dumps(
                    {
                        "question": observation["evidence"].get("question"),
                        "selected": observation["evidence"].get("selected"),
                        "key": observation["evidence"].get("key"),
                        "sources": observation["evidence"].get("sources", []),
                    },
                    ensure_ascii=False,
                ),
                "model": "",
                "prompt_version": prompt_version,
            },
        )


def classify_and_store(
    course_id: UUID, run: PracticeRun, suite: PracticeSuite
) -> PracticeRun:
    """Best-effort labels for one submitted run; never fail the submission."""
    try:
        drafts = classify(course_id, run, suite)
    except Exception:  # noqa: BLE001 - a label must not block a saved attempt
        logger.warning("misconception classification failed", exc_info=True)
        return run
    if not drafts:
        return run
    try:
        with connection() as conn:
            store(conn, course_id, run, drafts)
            conn.commit()
    except Exception:  # noqa: BLE001
        logger.warning("misconception labels could not be stored", exc_info=True)
    return run.model_copy(
        update={
            "misconceptions": [
                RunMisconception(
                    question_index=draft.question_index,
                    pattern=draft.pattern,
                    label=_label(draft.pattern),
                    explanation=draft.explanation,
                )
                for draft in drafts
            ]
        }
    )
