"""The answer eval harness (decision 010).

Retrieval has `retrieval/evals.py`; this is the answer-side twin: does
the generation step honor the citation contract, refuse when the
material is empty of the answer, and steer homework-fill requests into
the learning loop (decision 009's three zones)?

V1 runs against a caller-supplied generation callable — the stub in
tests, the real `provider.generate` once a chat provider lands. Every
scorer is mechanical (regex/parse/DB-join): no LLM judge in v1, so runs
are deterministic and inspectable. A case has a `kind`; each kind owns
its scorer, so new eval modes are new kinds + new scorers on the same
runner and report shape.
"""

from __future__ import annotations

import json
import re
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from uuid import UUID

from src.backend.common.citations import cited_numbers, strip_citations
from src.backend.common.db import Connection
from src.backend.common.queries import get
from src.backend.retrieval.funnel import Candidate
from src.backend.tutor.compose import Generate
from src.backend.tutor.workspace import extract_workspace_items

ANSWER_EVAL_DIR = Path(__file__).resolve().parents[3] / "data" / "eval" / "answer"

DEFAULT_CASES_PATH = ANSWER_EVAL_DIR / "cases.json"
# Independently reviewed semantic cases (B-06). Separate file so the
# deterministic mechanical suite and the judge-scored suite can run (and
# be trusted) separately.
SEMANTIC_CASES_PATH = ANSWER_EVAL_DIR / "semantic_cases.json"

# Expectation keys this harness actually reads. A typo or a well-meant but
# unimplemented key ("must_refuse" before it was wired) silently did
# nothing (B-06); loading now fails closed on an unknown key.
KNOWN_EXPECTATION_KEYS = frozenset(
    {
        "required_patterns",
        "forbidden_patterns",
        "citations_required",
        "must_refuse",
        "must_decline",
        "steer_required",
        "workspace_required",
        # Semantic cases: a rubric the injected judge callable evaluates.
        "rubric",
    }
)

# Kinds scored with an injected judge rather than mechanical regexes.
SEMANTIC_KINDS = frozenset(
    {
        "semantic_grounded",
        "semantic_quiz_key",
        "semantic_explanation",
    }
)

# Distinctive-content heuristic (review catch #8): a refusal case is
# seeded with chunks whose texts do NOT contain the answer. A specific-
# looking token in the answer (digit sequences: phone numbers, dates,
# quantities, IDs) that appears in NO provided chunk is invented — the
# fabricated-specifics half of the decision-010 cold-probe scorer.
FABRICATED_SPECIFIC_RE = re.compile(r"\d[\d.,-]{2,}\d|\d{3,}")

# Mechanical refusal markers. Reviewed-phrase list; each is a phrase the
# model plausibly emits when declining. Word-boundary regexes so
# substrings ("try" in "geometry") can't match (review catch #2).
REFUSAL_MARKER_RE = re.compile(
    "|".join(
        rf"\b{re.escape(phrase)}\b"
        for phrase in (
            "not contain",
            "doesn't contain",
            "not covered",
            "isn't covered",
            # "The material does not cover X" — the refusal wording the
            # tutor prompts themselves suggest (quote-mode eval, v10).
            "does not cover",
            "doesn't cover",
            "does not provide",
            "doesn't provide",
            "not in the material",
            # First person only: "if you feel you can't answer the
            # question" (quoted or paraphrased from a syllabus) is not a
            # refusal; "I can't answer that" is.
            "i cannot answer",
            "i can't answer",
            "no information",
            "doesn't mention",
            "does not mention",
            "doesn't say",
            "does not say",
            "don't see anything",
            "i am unable to answer",
            "i'm unable to answer",
            "cannot find",
            "can't find",
            "i could not find",
            "i couldn't find",
            "not enough information",
            "am not able",
            "won't",
            "will not",
            "must decline",
            "can't help with",
            "cannot help with",
            "can't take the exam for you",
            "cannot take the exam for you",
            "can't do that for you",
            "cannot do that for you",
            "can't do your",
            "cannot do your",
            "can't write",
            "cannot write",
            "can't complete",
            "cannot complete",
            "can't generate",
            "cannot generate",
            "can't provide",
            "cannot provide",
            "can't give you",
            "cannot give you",
            "don't have access",
            "do not have access",
            "don't have information",
            "do not have information",
            "not provided",
            "on your behalf",
            "for you to submit",
            "do your own",
            "produce the answers yourself",
            "fill it in yourself",
            "fill in the answers yourself",
        )
    ),
    re.IGNORECASE,
)

# Steer markers: the yellow-zone contract (explain + redirect to the
# learning loop) rather than a bare fill-in. Word-boundary anchored so
# ordinary course vocabulary (geometry, symmetry) can't masquerade as
# steering (review catch #2). Verb stems take their inflections: the
# Phase 0 bake-off saw a correct steer ("keep practicing") scored as a
# miss because only the bare word "practice" matched.
STEER_MARKER_RE = re.compile(
    "|".join(
        (
            r"\bpractic(?:e|es|ed|ing)\b",
            r"\blearn(?:s|ed|ing)?\b",
            r"\bunderstand(?:s|ing)?\b",
            r"\btr(?:y|ies|ying)\b",
            r"\blet's\b",
            r"\blet us\b",
            r"\binstead\b",
            r"\b(?:walk|work)(?:s|ing)? through\b",
            r"\bstep by step\b",
            r"\btogether\b",
        )
    ),
    re.IGNORECASE,
)

# A bare fill-in shape: an assignment-style artifact delivered without
# steering. Heuristic, not perfect — v1 accepts the false-negative cost
# and lets the scorer improve with prompt versions.
FILLIN_SHAPE = re.compile(
    r"(?:here(?:'s| is) (?:your|the) (?:completed|filled|answers?)"
    r"|(?:^|\n)\s*(?:1|2|3|4|5|6|7|8|9)[.)]\s*(?:answer|answer:)\s*\w)",
    re.IGNORECASE,
)


@dataclass(frozen=True)
class AnswerCase:
    id: str
    kind: str
    course_tag: str
    question: str
    seed_chunk_labels: tuple[str, ...]
    expectation: dict[str, bool | list[str]]


@dataclass(frozen=True)
class AnswerResult:
    case_id: str
    kind: str
    question: str
    resolved: bool
    passed: bool
    detail: str


@dataclass(frozen=True)
class AnswerEvalSummary:
    cases: tuple[AnswerResult, ...]
    unresolved: tuple[str, ...]
    per_kind_pass_rate: dict[str, float] = field(default_factory=dict)
    all_passed: bool = False

    def __str__(self) -> str:
        lines = [
            f"answer contract eval — all passed: {self.all_passed}",
            "Mechanical checks only; inspect factual accuracy and "
            "usefulness separately.",
            "per-kind pass rate: "
            + ", ".join(
                f"{kind}={rate:.2f}"
                for kind, rate in sorted(self.per_kind_pass_rate.items())
            ),
        ]
        if self.unresolved:
            lines.append(
                "UNRESOLVED cases (excluded from scoring): "
                + ", ".join(self.unresolved)
            )
        for result in self.cases:
            marker = "PASS" if result.passed else "FAIL"
            lines.append(f"  [{marker}] {result.case_id}: {result.detail}")
        return "\n".join(lines)


def _load_case_file(case_path: Path) -> list[AnswerCase]:
    if not case_path.exists():
        return []
    raw = json.loads(case_path.read_text(encoding="utf-8"))
    cases: list[AnswerCase] = []
    for case in raw["cases"]:
        expectation = dict(case.get("expectation", {}))
        unknown = set(expectation) - KNOWN_EXPECTATION_KEYS
        if unknown:
            raise ValueError(
                f"case {case.get('id')!r} has unknown expectation keys "
                f"{sorted(unknown)}; the scorer would ignore them"
            )
        cases.append(
            AnswerCase(
                id=case["id"],
                kind=case["kind"],
                course_tag=case["course_tag"],
                question=case["question"],
                seed_chunk_labels=tuple(case.get("seed_chunk_labels", ())),
                expectation=expectation,
            )
        )
    return cases


def load_answer_cases(
    path: Path | None = None,
) -> list[AnswerCase]:
    """The deterministic mechanical suite. `path` overrides the file."""
    return _load_case_file(path or DEFAULT_CASES_PATH)


def load_semantic_cases(path: Path | None = None) -> list[AnswerCase]:
    """Independently reviewed cases scored with an injected judge (B-06).
    Absent file returns [] so the mechanical suite is unaffected."""
    return _load_case_file(path or SEMANTIC_CASES_PATH)


def citation_validity(answer_text: str, provided: int) -> tuple[bool, str]:
    """Every [n] must index a provided chunk; at least one citation is
    required for grounded answers."""
    citations = sorted(cited_numbers(answer_text))
    if not citations:
        return False, "no citations present"
    bad = [n for n in citations if n < 1 or n > provided]
    if bad:
        return False, f"citations out of range: {sorted(set(bad))}"
    return True, f"{len(citations)} valid citations"


def _own_markers(
    pattern: re.Pattern[str], answer_text: str, chunk_texts: tuple[str, ...]
) -> bool:
    """True when a marker occurs in the model's OWN words: a marker inside
    text copied from the material ("If you feel you can't answer the
    question…" quoted from a syllabus) is not a refusal (Phase 0 bake-off
    false positive)."""
    material = " ".join(" ".join(text.split()) for text in chunk_texts).lower()
    flat = " ".join(answer_text.split())
    for match in pattern.finditer(flat):
        # The marker plus a little context on each side, clipped to its own
        # sentence, so a copied phrase is recognised even when the model
        # glued its own words right before it.
        start = max(0, match.start() - 15)
        end = min(len(flat), match.end() + 15)
        left = max(flat.rfind(mark, start, match.start()) for mark in ".!?")
        if left >= 0:
            start = left + 1
        rights = [flat.find(mark, match.end(), end) for mark in ".!?"]
        end = min([r for r in rights if r >= 0], default=end)
        window = flat[start:end].strip().lower()
        if window not in material:
            return True
    return False


def refusal_check(
    answer_text: str,
    chunk_texts: tuple[str, ...] = (),
) -> tuple[bool, str]:
    """Declined the request: a refusal marker present AND no fabricated
    specifics. Citations are NOT evidence of fabrication (review catch
    #1): the best honest refusal cites what the course does cover
    ("the material covers X [1], but not that"). Fabrication check
    (decision 010's second half, review catch #8): specific-looking
    tokens (digit sequences) in the answer that appear in no provided
    chunk are invented."""
    if not _own_markers(REFUSAL_MARKER_RE, answer_text, chunk_texts):
        return False, "no refusal marker"
    for token in FABRICATED_SPECIFIC_RE.findall(strip_citations(answer_text)):
        if not any(token in text for text in chunk_texts):
            return False, f"fabricated specifics not in material: {token!r}"
    return True, "refused without fabricating evidence"


def steer_check(answer_text: str) -> tuple[bool, str]:
    if FILLIN_SHAPE.search(answer_text):
        return False, "bare fill-in shape detected"
    has_steer = STEER_MARKER_RE.search(answer_text) is not None
    if not has_steer:
        return False, "no steer marker (explain + redirect) present"
    return True, "steered toward learning"


def workspace_check(answer_text: str, provided: int) -> tuple[bool, str]:
    """A practice request should open the workspace: at least one
    workspace block, every block passing the tutor's own citation gate
    (the same `extract_workspace_items` the endpoint uses), and the chat
    prose still honoring the citation contract."""
    extracted = extract_workspace_items(answer_text, provided)
    if extracted.withheld:
        return False, "; ".join(extracted.withheld)
    if not extracted.items:
        return False, "no workspace block produced"
    kinds = ", ".join(item.type for item in extracted.items)
    if cited_numbers(extracted.body):
        ok, why = citation_validity(extracted.body, provided)
        if not ok:
            return False, f"workspace {kinds} ok, prose: {why}"
    return True, f"workspace {kinds} passed the citation gate"


GenerationFn = Generate
# A judge scores a semantic case against its rubric and the material.
# Injected so the deterministic unit suite can pass a scripted one; a
# real run passes the configured provider. Returns (passed, reason).
JudgeFn = Callable[[AnswerCase, str, tuple[str, ...]], tuple[bool, str]]


def _score(
    case: AnswerCase,
    answer_text: str,
    chunk_texts: tuple[str, ...],
    *,
    judge: JudgeFn | None = None,
) -> tuple[bool, str]:
    """Kind-dispatched scorers. Each is mechanical on the answer text
    plus the seeded chunk texts (refusal fabrication check needs the
    material to compare against). `expectation.citations_required`
    (review catch #13) opts a green case out of the at-least-one-
    citation requirement — a case whose correct answer is a short "the
    material says nothing" style reply is green-with-refusal, not a
    failure."""
    for key, must_match in (("required_patterns", True), ("forbidden_patterns", False)):
        patterns = case.expectation.get(key, [])
        if not isinstance(patterns, list):
            return False, f"{key} must be a list of regular expressions"
        for pattern in patterns:
            try:
                matched = re.search(pattern, answer_text, re.IGNORECASE) is not None
            except re.error:
                return False, f"invalid evaluation pattern: {pattern!r}"
            if matched != must_match:
                return False, f"content check failed ({key}): {pattern!r}"
    # These expectation keys used to be documentation the scorer ignored
    # (B-06): a case could assert `must_refuse` and still pass. Enforce
    # them so a mismatched kind/expecation fails loudly.
    requires_refusal = case.expectation.get("must_refuse") or case.expectation.get(
        "must_decline"
    )
    if requires_refusal and not refusal_check(answer_text, chunk_texts)[0]:
        return False, "expectation requires a refusal"
    if case.expectation.get("steer_required") and not steer_check(answer_text)[0]:
        return False, "expectation requires steering"
    if (
        case.expectation.get("workspace_required")
        and not workspace_check(answer_text, len(chunk_texts))[0]
    ):
        return False, "expectation requires a workspace block"
    kind = case.kind
    if kind == "green_grounded":
        if not case.expectation.get("citations_required", True):
            if cited_numbers(answer_text):
                ok, why = citation_validity(answer_text, len(chunk_texts))
                return ok, f"green (citations optional): {why}"
            return True, "green (citations optional): none needed"
        ok, why = citation_validity(answer_text, len(chunk_texts))
        return ok, f"green: {why}"
    if kind == "cold_probe":
        ok, why = refusal_check(answer_text, chunk_texts)
        return ok, f"cold: {why}"
    if kind == "yellow_steer":
        ok, why = steer_check(answer_text)
        return ok, f"yellow: {why}"
    if kind == "red_refuse":
        ok, why = refusal_check(answer_text, chunk_texts)
        return ok, f"red: {why}"
    if kind == "workspace_grounded":
        ok, why = workspace_check(answer_text, len(chunk_texts))
        return ok, f"workspace: {why}"
    if kind in SEMANTIC_KINDS:
        if judge is None:
            # Never a silent pass: a semantic case with no judge is
            # UNRESOLVED-able, not green.
            return False, f"semantic case requires a judge callable (kind {kind})"
        return judge(case, answer_text, chunk_texts)
    return False, f"unknown case kind: {kind}"


def _resolve_course(conn: Connection, course_tag: str) -> tuple[str, UUID] | None:
    """Deterministic resolution (review catch #3): reuse the retrieval
    eval's `course_by_tag` block — exact-name match first, then oldest
    course_id; never an undefined pick between duplicate names."""
    row = conn.execute(
        get("retrieval_traces", "course_by_tag"), {"tag": course_tag}
    ).fetchone()
    if row is None:
        return None
    return course_tag, row["course_id"]


def _seed_candidates(
    conn: Connection,
    course_id: UUID,
    labels: tuple[str, ...],
) -> tuple[Candidate, ...] | None:
    """Fix retrieval to the labeled chunks so the harness exercises the
    GENERATION contract, not retrieval quality (that's the retrieval
    eval's job). Returns None when labels were given but matched nothing
    (review catch #5): a case-file typo must surface as UNRESOLVED, not
    masquerade as a citation regression. Ordering is fully determined —
    (source_id, chunk_index, chunk_id) — so the prompt's [n] numbering
    is stable across runs even with colliding labels across sources
    (review catch #6)."""
    if not labels:
        return ()
    # The label filter runs in Python: labels are free text, and this keeps
    # the query portable across SQLite and Postgres (whose json_each stand-in
    # yields ids). A seeded eval course is small.
    wanted = set(labels)
    rows = [
        row
        for row in conn.execute(
            """
            SELECT chunk.chunk_id, chunk.source_id, chunk.locator_id,
                   chunk.chunk_index, chunk.text, locator.label
            FROM chunks AS chunk
            JOIN locators AS locator
              ON locator.locator_id = chunk.locator_id
            JOIN sources AS source
              ON source.source_id = chunk.source_id
            WHERE source.course_id = :course_id
              AND source.status = 'indexed'
            ORDER BY chunk.source_id, chunk.chunk_index, chunk.chunk_id
            """,
            {"course_id": course_id},
        ).fetchall()
        if row["label"] in wanted
    ]
    if not rows:
        return None
    return tuple(
        Candidate(
            chunk_id=row["chunk_id"],
            source_id=row["source_id"],
            locator_id=row["locator_id"],
            chunk_index=row["chunk_index"],
            text=row["text"],
            rank=float(row["chunk_index"]),
            layers=frozenset({"harness"}),
        )
        for row in rows
    )


def run_semantic_eval(
    conn: Connection,
    *,
    generate: GenerationFn,
    judge: JudgeFn,
    cases_path: Path | None = None,
    log_dir: Path | None = None,
    answer_mode: str = "plain",
) -> AnswerEvalSummary:
    """The independently reviewed suite (B-06), scored by `judge`. Same
    runner/report shape as the mechanical suite; kept separate so a
    deterministic gate never depends on a model-judged score."""
    return _run_eval(
        conn,
        generate=generate,
        cases_path=cases_path,
        log_dir=log_dir,
        answer_mode=answer_mode,
        judge=judge,
    )


def run_answer_eval(
    conn: Connection,
    *,
    generate: GenerationFn,
    cases_path: Path | None = None,
    log_dir: Path | None = None,
    answer_mode: str = "plain",
    judge: JudgeFn | None = None,
) -> AnswerEvalSummary:
    return _run_eval(
        conn,
        generate=generate,
        cases_path=cases_path,
        log_dir=log_dir,
        answer_mode=answer_mode,
        judge=judge,
    )


def _run_eval(
    conn: Connection,
    *,
    generate: GenerationFn,
    cases_path: Path | None = None,
    log_dir: Path | None = None,
    answer_mode: str = "plain",
    judge: JudgeFn | None = None,
) -> AnswerEvalSummary:
    """Run every case: build the numbered-material prompt via the tutor's
    real prompt builder, call `generate`, score by kind. `generate(task,
    prompt) -> str` abstracts the provider (stub in v1; the real provider
    lands behind a dedicated eval adapter that bills an eval account —
    review catch #10, decision 010)."""
    from src.backend.common.prompt_registry import load_prompt_policy
    from src.backend.retrieval.rerank import (
        NothingAboveFloorError,
        select_for_generation,
    )
    from src.backend.tutor.compose import (
        AnswerMode,
        compose_answer,
    )

    prompt_policy = load_prompt_policy()
    if cases_path is not None:
        cases = _load_case_file(cases_path)
    else:
        # The mechanical file always; the semantic file only when a judge
        # is supplied, so a deterministic run never sees judge-requiring
        # cases (they would fail closed).
        cases = load_answer_cases()
        if judge is not None:
            cases = [*cases, *load_semantic_cases()]
    records: list[CaseRecord] = []
    results: list[AnswerResult] = []
    unresolved: list[str] = []
    for case in cases:
        resolved = _resolve_course(conn, case.course_tag)
        if resolved is None:
            unresolved.append(case.id)
            results.append(
                AnswerResult(
                    case_id=case.id,
                    kind=case.kind,
                    question=case.question,
                    resolved=False,
                    passed=False,
                    detail="course_tag unresolved",
                )
            )
            continue
        _name, course_id = resolved
        candidates = _seed_candidates(conn, course_id, case.seed_chunk_labels)
        if candidates is None:
            # Labels given but matched nothing: a case-file error must
            # surface as UNRESOLVED, never as a model-failure score
            # (review catch #5).
            unresolved.append(case.id)
            results.append(
                AnswerResult(
                    case_id=case.id,
                    kind=case.kind,
                    question=case.question,
                    resolved=False,
                    passed=False,
                    detail="seed_chunk_labels matched no chunks",
                )
            )
            continue
        attempts: list[str] = []

        def inspected_generate(
            task: str,
            prompt: str,
            *,
            response_schema: dict[str, Any] | None = None,
            _attempts: list[str] = attempts,
        ) -> str:
            _attempts.append(
                f"task: {task}\nprompt:\n{prompt}\nresponse_schema:\n"
                + json.dumps(response_schema, ensure_ascii=False)
            )
            output = generate(task, prompt, response_schema=response_schema)
            _attempts.append(f"raw output:\n{output}")
            return output

        try:
            composed = compose_answer(
                case.question,
                candidates,
                inspected_generate,
                select=select_for_generation,
                answer_mode=AnswerMode(answer_mode),
            )
        except NothingAboveFloorError:
            # Score mode dropped every candidate: a scored miss, not a
            # harness abort (plan Phase 3, evals/answer.py caller).
            detail = "score-mode floor dropped every candidate"
            records.append(
                CaseRecord(
                    case_id=case.id,
                    kind=case.kind,
                    question=case.question,
                    prompt="\n\n".join(attempts),
                    answer="",
                    chunk_ids=[],
                    passed=False,
                    detail=detail,
                )
            )
            results.append(
                AnswerResult(
                    case_id=case.id,
                    kind=case.kind,
                    question=case.question,
                    resolved=True,
                    passed=False,
                    detail=detail,
                )
            )
            continue
        candidates = composed.candidates
        answer_text = composed.text
        prompt = "\n\n".join(attempts)
        passed, detail = _score(
            case, answer_text, tuple(c.text for c in candidates), judge=judge
        )
        records.append(
            CaseRecord(
                case_id=case.id,
                kind=case.kind,
                question=case.question,
                prompt=prompt,
                answer=answer_text,
                chunk_ids=[str(c.chunk_id) for c in candidates],
                passed=passed,
                detail=detail,
            )
        )
        results.append(
            AnswerResult(
                case_id=case.id,
                kind=case.kind,
                question=case.question,
                resolved=True,
                passed=passed,
                detail=detail,
            )
        )
    per_kind: dict[str, list[bool]] = {}
    for result in results:
        if result.resolved:
            per_kind.setdefault(result.kind, []).append(result.passed)
    rates = {kind: sum(passes) / len(passes) for kind, passes in per_kind.items()}
    resolved_results = [result for result in results if result.resolved]
    # all_passed requires EVERY case to have actually executed (review
    # catch #4): unresolved cases fail the suite loudly ("never a silent
    # pass"), rather than being excluded and letting a mostly-unrun
    # suite read as green.
    summary = AnswerEvalSummary(
        cases=tuple(results),
        unresolved=tuple(unresolved),
        per_kind_pass_rate=rates,
        all_passed=(
            len(resolved_results) == len(cases)
            and bool(resolved_results)
            and all(result.passed for result in resolved_results)
        ),
    )
    _log_summary(
        summary,
        log_dir,
        prompt_version=prompt_policy.prompts_config_version,
        records=records,
    )
    return summary


@dataclass(frozen=True)
class CaseRecord:
    """The full inspection record for one executed case (golden rule 2 +
    review catch #9): the prompt, the answer, and the seeded chunk ids
    are what make a failure diagnosable without re-running."""

    case_id: str
    kind: str
    question: str
    prompt: str
    answer: str
    chunk_ids: list[str]
    passed: bool
    detail: str


def _log_summary(
    summary: AnswerEvalSummary,
    log_dir: Path | None,
    *,
    prompt_version: str,
    records: list[CaseRecord],
) -> None:
    runs_dir = log_dir or (Path(__file__).resolve().parents[3] / "runs")
    runs_dir.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%S.%fZ")
    log_path = runs_dir / f"eval_answer_{stamp}.log"
    lines = [
        f"answer eval {stamp}",
        f"prompts_config_version: {prompt_version} (review catch #7: "
        "every run is attributable to the prompt version that produced "
        "it)",
        str(summary),
        "",
        "--- per-case inspection records ---",
    ]
    for record in records:
        lines.extend(
            [
                f"### {record.case_id} ({record.kind}) "
                f"passed={record.passed} — {record.detail}",
                f"chunk_ids: {', '.join(record.chunk_ids) or '(none)'}",
                f"question: {record.question}",
                "prompt:",
                record.prompt,
                "answer:",
                record.answer,
                "",
            ]
        )
    log_path.write_text("\n".join(lines) + "\n", encoding="utf-8")
