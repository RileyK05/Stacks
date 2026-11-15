"""Essay critique: comments on a draft, scored by harshness, never a rewrite."""

from __future__ import annotations

import re
from collections.abc import Sequence
from typing import Literal

from pydantic import ValidationError
from src.backend.common.citations import cited_numbers
from src.backend.common.companion_config import CritiquePolicy, load_companion_policy
from src.backend.common.prompt_registry import load_prompt
from src.backend.common.schemas.work import (
    ContextCoverage,
    CritiqueFinding,
    CritiqueModelOutput,
    CritiqueResult,
    EssayGenre,
    PriorFindingStatus,
    WorkCitation,
    WorkSession,
)
from src.backend.retrieval.funnel import Candidate

CRAFT_GENRES = frozenset({"creative", "reflective"})
FALLACY_LABELS = {
    "straw_man": "straw man",
    "false_dilemma": "false dilemma",
    "hasty_generalization": "hasty generalization",
    "post_hoc": "post hoc",
    "appeal_to_authority": "appeal to authority",
    "circular": "circular",
    "slippery_slope": "slippery slope",
    "ad_hominem": "ad hominem",
    "equivocation": "equivocation",
    "unsupported_claim": "unsupported claim",
    "missing_counterargument": "missing counterargument",
}
DIMENSION_LABELS = {
    "requirements": "Requirements",
    "reasoning": "Reasoning",
    "evidence": "Evidence",
    "structure": "Structure",
    "craft": "Craft",
    "clarity": "Clarity",
}
_REWRITE = re.compile(
    r"\b(?:re)?write\b.{0,80}\b(?:essay|paper|paragraph|draft|assignment|story|"
    r"section)\b"
    r"|\b(?:rewrite|redraft)\b.{0,40}\b(?:it|this|the draft|my draft)\b"
    r"|\b(?:complete|finish)\b.{0,40}\b(?:essay|paper|assignment|draft)\b"
    r"|\bmake (?:it|this|the essay|the draft) (?:perfect|better|stronger)\b"
    r"|\bdraft (?:the|my|a) (?:essay|paragraph|paper)\b",
    re.IGNORECASE | re.DOTALL,
)
_WORDS = re.compile(r"\w{3,}")


def finding_cap(score: int, policy: CritiquePolicy | None = None) -> int:
    policy = policy or load_companion_policy().critique
    span = score - policy.score_min
    return round(policy.cap_base + span * policy.cap_rise / policy.cap_span)


def band_name(score: int, policy: CritiquePolicy | None = None) -> str:
    policy = policy or load_companion_policy().critique
    if score < policy.strong_from:
        return "rough"
    if score < policy.severe_from:
        return "strong"
    return "severe"


def critique_instruction(score: int, genre: str, behavior: str) -> str:
    return "\n".join(
        (
            load_prompt("companion_work"),
            behavior,
            load_prompt("companion_critique"),
            load_prompt(f"companion_critique_{band_name(score)}"),
            load_prompt(f"companion_critique_{genre}"),
        )
    )


_ADVICE = re.compile(
    r"^\s*(?:"
    r"(?:how|what|where|when|why|which|who)\b"
    r"|(?:can|could|would|will|may) (?:you|someone|anybody)\s+"
    r"(?:help|advise|suggest|tell|explain|show|give)\b"
    r"|(?:any |some |give me |i (?:want|need) )"
    r"(?:tips|advice|feedback|suggestions|ideas|thoughts|guidance|direction)\b"
    r")",
    re.IGNORECASE,
)
# A direct demand to produce the text, even phrased as a question ("Can you help
# me rewrite this paragraph?"). Asking *how* is advice (R4-NEW-h); asking for the
# rewrite is not (R5-NEW-i).
_DEMAND = re.compile(r"\b(?:rewrite|redraft|finish|complete)\b", re.IGNORECASE)


def refuses_rewrite(instruction: str) -> bool:
    """A demand for the text itself is refused; asking how to write is advice
    the critic may answer (R4-NEW-h)."""
    if not _REWRITE.search(instruction):
        return False
    return not (_ADVICE.match(instruction) and not _DEMAND.search(instruction))


def _words(text: str) -> set[str]:
    return set(_WORDS.findall(text.casefold()))


def _overlap(text: str, words: set[str]) -> int:
    return len(words & _words(text))


def reserve_course_evidence(
    ranked: Sequence[Candidate],
    pool: Sequence[Candidate],
    query: str,
    *,
    source_budget: int,
    syllabus_chars: int,
    syllabus_chunks: int,
) -> tuple[list[Candidate], bool]:
    """Keep up to `syllabus_chunks` syllabus passages ahead of other evidence."""
    words = _words(query)
    seen: set[object] = set()
    unique: list[Candidate] = []
    for candidate in pool:
        if candidate.chunk_id in seen:
            continue
        seen.add(candidate.chunk_id)
        unique.append(candidate)
    syllabus = sorted(
        (c for c in unique if c.source_type == "syllabus"),
        key=lambda c: (-_overlap(c.text, words), c.chunk_index),
    )
    chosen: list[Candidate] = []
    used = 0
    for candidate in syllabus:
        if len(chosen) >= syllabus_chunks:
            break
        if used + len(candidate.text) > min(syllabus_chars, source_budget):
            continue
        chosen.append(candidate)
        used += len(candidate.text)
    taken = {c.chunk_id for c in chosen}
    for candidate in ranked:
        if candidate.chunk_id in taken:
            continue
        if used + len(candidate.text) > source_budget:
            continue
        chosen.append(candidate)
        taken.add(candidate.chunk_id)
        used += len(candidate.text)
    return chosen, any(c.source_type == "syllabus" for c in chosen)


def critique_context(
    text: str,
    *,
    query: str,
    score: int,
    selection: str,
    syllabus_text: str,
    avoid: set[int],
) -> tuple[str, ContextCoverage]:
    policy = load_companion_policy()
    critique = policy.critique
    width = policy.section_chars
    sections = [text[i : i + width] for i in range(0, len(text), width)] or [text]
    budget = policy.document_context_chars
    if score < critique.edge_sections_from:
        budget = min(budget, critique.low_context_chars)
    rank_words = _words(syllabus_text) or _words(query)

    def add(chosen: list[int], used: int, index: int) -> tuple[list[int], int, bool]:
        if index in chosen or index < 0 or index >= len(sections):
            return chosen, used, False
        cost = len(sections[index]) + (8 if chosen else 0)
        if chosen and used + cost > budget:
            return chosen, used, False
        return [*chosen, index], used + cost, True

    chosen: list[int] = []
    used = 0
    if selection and selection in text:
        start = text.find(selection)
        end = start + len(selection)
        cursor = 0
        for index, section in enumerate(sections):
            if start < cursor + len(section) and end > cursor:
                chosen, used, _ = add(chosen, used, index)
            cursor += len(section)
    if not avoid and len(text) <= budget:
        chosen = list(range(len(sections)))
    else:
        candidates = list(range(len(sections)))
        if avoid:
            unread = [i for i in candidates if (i + 1) not in avoid]
            if not unread:
                raise ValueError(
                    "The last critique already covered every section of this draft."
                )
            candidates = unread
        elif score >= critique.edge_sections_from:
            chosen, used, _ = add(chosen, used, 0)
            if len(sections) > 1:
                chosen, used, _ = add(chosen, used, len(sections) - 1)
        ranked = sorted(
            candidates, key=lambda i: (-_overlap(sections[i], rank_words), i)
        )
        for index in ranked:
            chosen, used, _ = add(chosen, used, index)
        if not chosen and ranked:
            chosen = [ranked[0]]
    ordered = sorted(set(chosen))
    content = "\n\n".join(f"[D{i + 1}] {sections[i]}" for i in ordered)
    coverage = ContextCoverage(
        total_sections=len(sections),
        included_sections=[i + 1 for i in ordered],
        complete=len(ordered) == len(sections),
    )
    return content, coverage


def prior_statuses(work: WorkSession, document_text: str) -> list[PriorFindingStatus]:
    previous = next(
        (turn.reply.critique for turn in reversed(work.turns) if turn.reply.critique),
        None,
    )
    if previous is None:
        return []
    return [
        PriorFindingStatus(
            original=finding.original,
            feedback=finding.feedback,
            status=(
                "still_present"
                if finding.original in document_text
                else "passage_changed"
            ),
        )
        for finding in previous.findings
    ]


def latest_included(work: WorkSession) -> set[int] | None:
    for turn in reversed(work.turns):
        if turn.reply.critique is not None:
            return set(turn.reply.critique.coverage.included_sections)
    return None


def _related(word: str, other: str) -> bool:
    """Morphological near-match: "unsupported" vs "supported", "hasty" vs
    "hastily", "generalization" vs "generalize". A shared 4-character
    substring is too loose ("determine" ≈ "ad hominem"), so words must match
    whole, contain one another, or share a 5-character stem (R5-NEW-a)."""
    if word == other:
        return True
    if len(word) >= 5 and len(other) >= 5 and (word in other or other in word):
        return True
    shorter, longer = sorted((word, other), key=len)
    return len(shorter) >= 5 and shorter[:5] == longer[:5]


_LABEL_STOP = frozenset(
    {"a", "an", "the", "to", "of", "and", "or", "for", "in", "on", "by"}
)


def _names_fallacy(feedback: str, fallacy: str) -> bool:
    """The feedback must engage the assigned fallacy. The label is not asked
    for verbatim, so its words may appear in any inflection ("post-hoc",
    "generalize hastily"); a feedback that shares nothing with the label is
    commenting on something else (R4-NEW-n). Stop-words in the label do not
    count: "to" would make every sentence name appeal to authority (R6-NEW-g)."""
    label = FALLACY_LABELS[fallacy].replace("-", " ")
    folded = feedback.casefold().replace("-", " ")
    if label.replace(" ", "") in folded.replace(" ", ""):
        return True
    words = [
        word for word in label.split() if len(word) >= 3 and word not in _LABEL_STOP
    ]
    return any(_related(word, other) for word in words for other in folded.split())


_INTERNAL_LABEL = re.compile(r"^\s*[a-z]+(?:_[a-z]+)+:\s*")


def _without_label(feedback: str) -> str:
    """A leading snake_case label ("unsupported_claim: …") is internal
    vocabulary, not student-facing prose (R5-NEW-n). The text it exposed
    must still read as a sentence (R6-NEW-h)."""
    rest = _INTERNAL_LABEL.sub("", feedback, count=1)
    # Feedback that carried no label is left exactly as written ("[1] shows",
    # "iPad"); only the word a removed label exposed is capitalized.
    if rest == feedback or not rest.strip():
        return feedback
    return rest[0].upper() + rest[1:]


def validate_findings(
    raw: dict[str, object],
    *,
    document_text: str,
    scope: str,
    genre: EssayGenre,
    cap: int,
    citations: list[WorkCitation],
    open_quotes: set[str],
) -> tuple[list[CritiqueFinding], list[WorkCitation]]:
    """Keep the findings that hold up. One unusable finding costs that
    finding, not the whole review (R4-NEW-n); a reply whose findings all
    fail is rejected so the student is not shown an empty critique as if
    the draft had none."""
    try:
        output = CritiqueModelOutput.model_validate(raw)
    except ValidationError as err:
        raise ValueError(
            "The critique did not match the review format. Try again."
        ) from err
    allowed = {citation.number for citation in citations}
    checked: list[CritiqueFinding] = []
    dropped: list[str] = []
    outside = (
        "The critique referred to a passage outside the reviewed draft. "
        "Try again or select a passage."
    )
    for finding in output.findings:
        original = finding.original
        if (
            not original.strip()
            or original not in document_text
            or original not in scope
        ):
            dropped.append(outside)
            continue
        if original in open_quotes:
            dropped.append(
                "The critique repeated a passage that is still in the draft. Try again."
            )
            continue
        if genre in CRAFT_GENRES and finding.fallacy != "none":
            dropped.append("A creative or reflective critique cannot assign a fallacy.")
            continue
        if finding.fallacy != "none" and not _names_fallacy(
            finding.feedback, finding.fallacy
        ):
            dropped.append("The critique named a fallacy it did not explain.")
            continue
        numbers = cited_numbers(finding.feedback)
        if not numbers.issubset(allowed):
            dropped.append("The critique cited a source it was not given.")
            continue
        # A craft note that cites a real supplied passage is a course judgment.
        grounding: Literal["course", "craft"] = finding.grounding
        if grounding == "craft" and numbers:
            grounding = "course"
        if grounding == "course" and not numbers:
            dropped.append(
                "A course-based comment needs a citation from the supplied passages."
            )
            continue
        feedback = _without_label(finding.feedback)
        checked.append(
            finding.model_copy(update={"grounding": grounding, "feedback": feedback})
        )
    if output.findings and not checked:
        raise ValueError(dropped[0] if dropped else outside)
    kept = checked[:cap]
    used_numbers: set[int] = set()
    for finding in kept:
        used_numbers.update(cited_numbers(finding.feedback))
    return kept, [citation for citation in citations if citation.number in used_numbers]


def render_critique(result: CritiqueResult) -> str:
    parts: list[str] = []
    if result.note:
        parts.append(result.note)
    for finding in result.findings:
        label = DIMENSION_LABELS[finding.dimension]
        if finding.fallacy != "none":
            label = f"{label} · {FALLACY_LABELS[finding.fallacy]}"
        parts.append(
            f"**{label}**\n\n**Draft passage**\n\n{finding.original}\n\n"
            f"**Feedback**\n\n{finding.feedback}"
        )
    if result.prior:
        lines = []
        for item in result.prior:
            name = "Still open" if item.status == "still_present" else "Passage edited"
            lines.append(f"- {name}: {item.original}")
        parts.append("**Earlier passages**\n\n" + "\n".join(lines))
    sections = ", ".join(str(number) for number in result.coverage.included_sections)
    if result.coverage.complete:
        scope = "All supplied sections were read."
    else:
        scope = (
            f"Sections {sections} of {result.coverage.total_sections} were read. "
            "This is not a review of the rest of the draft."
        )
    if result.syllabus_in_context:
        scope += " Syllabus passages were supplied."
    else:
        scope += " No syllabus passage was supplied, so no assignment rule was assumed."
    parts.append(scope)
    return "\n\n".join(parts)


def empty_note(coverage: ContextCoverage) -> str:
    sections = ", ".join(str(number) for number in coverage.included_sections) or "none"
    return f"No grounded objection in sections {sections}."
