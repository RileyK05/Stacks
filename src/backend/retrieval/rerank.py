"""Choose and order the chunks a model will read (plan §5.3, §6.4).

Fusion finds candidates; this decides what goes in the prompt: every
candidate is scored against the question by a cross-encoder, the best
come first, and only `generation_k` are kept. Fails open: if the reranker
cannot load, the fused order is kept (trimmed) and the answer still
happens.
"""

from __future__ import annotations

import logging
import math
from dataclasses import replace

from src.backend.common import provider
from src.backend.rag.config import load_policy as load_passage_policy
from src.backend.rag.segment import windows
from src.backend.retrieval import route
from src.backend.retrieval.config import RerankPolicy, load_rerank_policy
from src.backend.retrieval.funnel import PINNED_LAYERS, Candidate

logger = logging.getLogger(__name__)


class NothingAboveFloorError(RuntimeError):
    """Score mode dropped every candidate below the relevance floor. The
    callers map this to their existing "nothing relevant" path instead of
    answering from material that did not match (plan Phase 3)."""


def select_for_generation(
    question: str,
    candidates: tuple[Candidate, ...],
    policy: RerankPolicy | None = None,
    *,
    meta: dict[str, object] | None = None,
    require_relevance: bool = False,
    addressed: bool = False,
) -> tuple[Candidate, ...]:
    """`require_relevance` applies the policy's relevance gate: raise
    NothingAboveFloorError when the best candidate scores below
    `relevance_floor`. Only the tutor's answer path asks for it; an edit or
    a critique has other material to work from. `addressed` says retrieval
    already resolved an address in the question (`addressed_by_route`)."""
    policy = policy or load_rerank_policy()
    candidates = bound_passages(candidates)
    anchors = tuple(c for c in candidates if not c.context_for)
    context = tuple(c for c in candidates if c.context_for)
    if not anchors:
        return ()
    # A pinned label passage is never dropped by a cut or the floor; it is
    # only subject to the token budget in _with_context (plan Phase 1).
    pinned = tuple(c for c in anchors if c.layers & PINNED_LAYERS)
    rest = tuple(c for c in anchors if not c.layers & PINNED_LAYERS)
    gated = (
        require_relevance
        and policy.relevance_floor is not None
        and not pinned
        and not addressed
        and not _addressed(question)
    )
    if policy.mode == "score":
        return _select_scored(
            question, pinned, rest, context, policy, meta, gated=gated
        )
    slots = max(0, policy.generation_k - len(pinned))
    # One candidate needs no ordering, but the gate still has to score it.
    if not policy.enabled or not rest or (len(rest) == 1 and not gated):
        chosen = pinned + rest[:slots]
        _record_meta(meta, policy, "top_k", kept=len(chosen), dropped=0)
        return _with_context(chosen, context)
    try:
        scores = provider.rerank_scores(
            policy.model, question, [candidate.text for candidate in rest]
        )
        if len(scores) != len(rest) or not all(
            math.isfinite(float(score)) for score in scores
        ):
            raise ValueError("reranker returned invalid scores")
    except Exception:
        logger.exception(
            "reranker unavailable or returned invalid scores; keeping fused order"
        )
        chosen = pinned + rest[:slots]
        _record_meta(meta, policy, "top_k", kept=len(chosen), dropped=0)
        return _with_context(chosen, context)
    best = max(float(score) for score in scores)
    _check_relevance(best, policy, meta, gated=gated, mode="top_k", pool=len(rest))
    ranked = sorted(
        zip(scores, range(len(rest)), rest, strict=True),
        key=lambda item: (-item[0], item[1]),
    )
    chosen = pinned + tuple(candidate for _score, _i, candidate in ranked[:slots])
    _record_meta(
        meta,
        policy,
        "top_k",
        kept=len(chosen),
        dropped=max(0, len(rest) - slots),
        best=best,
    )
    return _with_context(chosen, context)


def addressed_by_route(route_info: dict[str, object]) -> bool:
    """Whether retrieval resolved a named author to a reading ("the Fraga
    reading"). Like a week, that is evidence the question is about the
    course, which the encoder cannot see in task wording."""
    return (
        route_info.get("author_filter") == "matched"
        or route_info.get("name_filter") == "matched"
    )


def _addressed(question: str) -> bool:
    """A question that names a week or a numbered label points at the course
    material by itself. The cross-encoder judges whether a passage answers
    a question, so it scores task wording ("Summarize the Week 4 readings")
    as low as an off-topic question; the gate must not refuse those."""
    addresses = route.parse_addresses(question)
    return bool(addresses.weeks or addresses.labels)


def _check_relevance(
    best: float,
    policy: RerankPolicy,
    meta: dict[str, object] | None,
    *,
    gated: bool,
    mode: str,
    pool: int,
) -> None:
    if not gated or policy.relevance_floor is None:
        return
    if best >= policy.relevance_floor:
        return
    _record_meta(meta, policy, mode, kept=0, dropped=pool, best=best)
    raise NothingAboveFloorError(
        f"best passage scored {best:.2f}, below the relevance floor "
        f"{policy.relevance_floor:.2f}"
    )


def _select_scored(
    question: str,
    pinned: tuple[Candidate, ...],
    rest: tuple[Candidate, ...],
    context: tuple[Candidate, ...],
    policy: RerankPolicy,
    meta: dict[str, object] | None,
    *,
    gated: bool = False,
) -> tuple[Candidate, ...]:
    """Score mode: score the whole pool and keep what clears the floor
    (absolute `min_score` and within `max_drop` of the best). Pins are always
    kept. Falls back to the top-k cut if the reranker is unavailable
    (plan-score-retrieval.md Phase 3)."""
    if not policy.enabled:
        slots = max(0, policy.generation_k - len(pinned))
        chosen = pinned + rest[:slots]
        _record_meta(
            meta, policy, "top_k", kept=len(chosen), dropped=max(0, len(rest) - slots)
        )
        return _with_context(chosen, context)
    if not rest:
        if not pinned:
            raise NothingAboveFloorError("no passage was retrieved to score")
        _record_meta(meta, policy, "score", kept=len(pinned), dropped=0)
        return _with_context(pinned, context)
    try:
        scores = provider.rerank_scores(
            policy.model, question, [candidate.text for candidate in rest]
        )
        if len(scores) != len(rest) or not all(
            math.isfinite(float(score)) for score in scores
        ):
            raise ValueError("reranker returned invalid scores")
    except Exception:
        logger.exception(
            "reranker unavailable in score mode; falling back to the top-k cut"
        )
        slots = max(0, policy.generation_k - len(pinned))
        chosen = pinned + rest[:slots]
        _record_meta(
            meta, policy, "top_k", kept=len(chosen), dropped=max(0, len(rest) - slots)
        )
        return _with_context(chosen, context)
    best = max(float(score) for score in scores)
    _check_relevance(best, policy, meta, gated=gated, mode="score", pool=len(rest))
    floor = max(policy.min_score, best - policy.max_drop)
    ranked = sorted(
        zip(scores, range(len(rest)), rest, strict=True),
        key=lambda item: (-item[0], item[1]),
    )
    # The floor decides relevance; generation_k still caps how much a small
    # model is asked to read. An uncapped pool would put the whole course
    # in the prompt (R6-NEW-l).
    slots = max(0, policy.generation_k - len(pinned))
    kept = [candidate for score, _i, candidate in ranked if float(score) >= floor][
        :slots
    ]
    chosen = pinned + tuple(kept)
    _record_meta(
        meta,
        policy,
        "score",
        kept=len(chosen),
        dropped=len(rest) - len(kept),
        best=best,
    )
    if not chosen:
        raise NothingAboveFloorError("no passage scored above the relevance floor")
    return _with_context(chosen, context)


def _record_meta(
    meta: dict[str, object] | None,
    policy: RerankPolicy,
    mode: str,
    *,
    kept: int,
    dropped: int,
    best: float | None = None,
) -> None:
    if meta is None:
        return
    meta.update(
        mode=mode,
        kept=kept,
        dropped=dropped,
        min_score=policy.min_score,
        max_drop=policy.max_drop,
        relevance_floor=policy.relevance_floor,
        best_score=round(best, 4) if best is not None else None,
    )


def _with_context(
    anchors: tuple[Candidate, ...], context: tuple[Candidate, ...]
) -> tuple[Candidate, ...]:
    ordered: list[Candidate] = []
    seen = set()
    remaining = load_passage_policy().generation_material_tokens
    for anchor in anchors:
        cost = _count(anchor.text)
        if cost > remaining:
            continue
        remaining -= cost
        group = [anchor]
        seen.add(anchor.chunk_id)
        related = sorted(
            (c for c in context if anchor.chunk_id in c.context_for),
            key=lambda c: (abs(c.chunk_index - anchor.chunk_index), c.chunk_index),
        )
        for candidate in related:
            if candidate.chunk_id not in seen:
                cost = _count(candidate.text)
                if cost > remaining:
                    continue
                remaining -= cost
                group.append(candidate)
                seen.add(candidate.chunk_id)
        ordered.extend(sorted(group, key=lambda c: c.chunk_index))
    return tuple(ordered)


def _count(value: str) -> int:
    try:
        return provider.embedding_token_count(value)
    except provider.ProviderUnavailableError:
        return len(value.encode("utf-8")) + 2


def material_budget(candidates: tuple[Candidate, ...]) -> tuple[Candidate, ...]:
    remaining = load_passage_policy().generation_material_tokens
    result = []
    for candidate in candidates:
        cost = _count(candidate.text)
        if cost > remaining:
            continue
        remaining -= cost
        result.append(candidate)
    return tuple(result)


def bound_passages(
    candidates: tuple[Candidate, ...], *, max_tokens: int | None = None
) -> tuple[Candidate, ...]:
    policy = load_passage_policy()
    limit = min(
        max_tokens or policy.retrieved_passage_tokens, policy.retrieved_passage_tokens
    )
    bounded = []

    for candidate in candidates:
        if _count(candidate.text) <= limit:
            bounded.append(candidate)
            continue
        # A whole passage carries its full chunk text and `window_start` is the
        # cursor to window from; a partial already holds only its window.
        base = candidate.window_start if candidate.partial else 0
        start = 0 if candidate.partial else candidate.window_start
        spans = windows(
            candidate.text[start:],
            limit,
            0,
            token_count=_count,
            max_windows=1,
        )
        if not spans:
            bounded.append(candidate)
            continue
        end = start + spans[0][1]
        bounded.append(
            replace(
                candidate,
                text=candidate.text[start:end],
                window_start=base + start,
                window_end=base + end,
                text_length=candidate.text_length or len(candidate.text),
                partial=True,
            )
        )
    return tuple(bounded)
