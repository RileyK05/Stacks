from __future__ import annotations

import re
from bisect import bisect_right
from collections.abc import Callable, Sequence
from dataclasses import dataclass

import numpy as np
from numpy.typing import ArrayLike
from src.backend.rag.config import PassagePolicy

_HEADING = re.compile(
    r"(?m)^(?:#{1,6}\s+.+|(?:chapter|section)\s+(?:\d+|[ivxlcdm]+)\b[^\n]*)$",
    re.IGNORECASE,
)
_PROOF_START = re.compile(r"(?im)^\s*(?:proof\b|demonstration\b)")
_PROOF_END = re.compile(r"(?im)(?:\bq\.?e\.?d\.?\s*$|[□∎]\s*$)")
_STATEMENT = re.compile(r"(?i)^\s*(?:theorem|lemma|proposition|corollary)\b")
_EXAMPLE_START = re.compile(r"(?i)^\s*(?:worked example|example)\s*(?:\d|:)")
_EXAMPLE_END = re.compile(r"(?i)^\s*end (?:of )?(?:worked )?example\b")
_LIST = re.compile(r"(?m)^\s*(?:[-*•]|\d+[.)])\s+\S")
_TABLE = re.compile(r"(?m)^\s*\|.+\|\s*$")
_TABLE_CAPTION = re.compile(
    r"(?is)^\s*(?:table|figure|fig\.?|chart|exhibit)\s+\d+(?:\.\d+)*[a-z]?\b.*$"
)
_TABLE_NOTE = re.compile(r"(?i)^\s*(?:source|sources|note|notes)\s*[:.]")
_EQUATION = re.compile(r"\$\$|\\\[|\\begin\{(?:equation|align)")
_DEFINITION = re.compile(r"(?i)^\s*(?:where|in which|here|with|that is)\b")
_WORD = re.compile(r"[^\W\d_]{2,}")
_SENTENCE_END = re.compile(r"[.!?][\"')\]]*(?:\s|$)")
# A proof, example, table, or equation is one unit. Splitting it would
# separate the claim from its ending, or a row from its header.
_ATOMIC = frozenset({"table", "equation", "proof", "example"})
# Edge texts sent to the boundary screen per call. The screen model is
# small, but a one-pair call still pays a fixed dispatch cost; batching a
# run of them removes that cost without holding a large activation buffer.
PREFETCH_SCREEN = 64


@dataclass(frozen=True)
class ContainerSpan:
    start: int
    end: int
    title: str
    level: int
    parent_index: int | None
    origin: str = "source"


@dataclass(frozen=True)
class PassageSpan:
    start: int
    end: int
    container_index: int | None
    kind: str
    boundary: str


@dataclass(frozen=True)
class Segmentation:
    containers: tuple[ContainerSpan, ...]
    passages: tuple[PassageSpan, ...]
    semantic_used: bool
    warning: str | None = None


def containers(text: str) -> tuple[ContainerSpan, ...]:
    headings = list(_HEADING.finditer(text))
    result: list[ContainerSpan] = []
    stack: list[int] = []
    for heading in headings:
        title = heading.group().strip()
        level = len(title) - len(title.lstrip("#")) if title.startswith("#") else 1
        while stack and result[stack[-1]].level >= level:
            stack.pop()
        end = next(
            (
                other.start()
                for other in headings
                if other.start() > heading.start()
                and (
                    len(other.group()) - len(other.group().lstrip("#"))
                    if other.group().startswith("#")
                    else 1
                )
                <= level
            ),
            len(text),
        )
        result.append(
            ContainerSpan(
                heading.start(),
                end,
                title.lstrip("# "),
                level,
                stack[-1] if stack else None,
            )
        )
        stack.append(len(result) - 1)
    return tuple(result)


def is_thin(text: str, minimum: int) -> bool:
    """True when a span is too small to retrieve on its own.

    A short complete sentence stays (a one-line definition is real
    evidence). A heading fragment, a blank, or a running head does not.
    """
    # Most spans are long: settle them from a prefix instead of counting
    # every character of every retrieved chunk (hot in retrieval).
    if sum(map(str.isalnum, text[: minimum * 4])) >= minimum:
        return False
    alnum = sum(map(str.isalnum, text))
    if alnum >= minimum:
        return False
    words = _WORD.findall(text)
    return not (len(words) >= 2 and _SENTENCE_END.search(text))


def _crosses(start: int, end: int, breaks: Sequence[int]) -> bool:
    index = bisect_right(breaks, start)
    return index < len(breaks) and breaks[index] < end


def _is_table_caption(block: str) -> bool:
    """A block that is only a short "Table 2.2 Race of …" caption (one or two
    lines). It belongs with the table it labels (R5-NEW-m)."""
    stripped = block.strip()
    return (
        len(stripped) <= 200
        and stripped.count("\n") <= 1
        and _TABLE_CAPTION.match(stripped) is not None
    )


def _is_table_note(block: str) -> bool:
    """A short "Source: …" / "Note: …" line directly after a table."""
    stripped = block.strip()
    return len(stripped) <= 600 and _TABLE_NOTE.match(stripped) is not None


def _prefix_limit(
    text: str, start: int, end: int, budget: int, count: Callable[[str], int]
) -> int:
    """Bracket the token boundary without repeatedly counting the entire tail."""
    width = max(64, budget * 2)
    fits = start
    while True:
        probe = min(end, start + width)
        if count(text[start:probe]) > budget:
            break
        fits = probe
        if fits == end:
            return end
        width *= 2
    lo, hi = fits, probe - 1
    while lo < hi:
        mid = (lo + hi + 1) // 2
        if count(text[start:mid]) <= budget:
            lo = mid
        else:
            hi = mid - 1
    return lo


def _split_oversized(
    text: str,
    start: int,
    end: int,
    kind: str,
    target: int,
    count: Callable[[str], int],
) -> list[tuple[int, int, str]]:
    """Cut a block down to `target` tokens without overlapping pieces.

    Sentence ends and newlines win. A single line that is still too long
    is cut on a space, then on a character, so a block cannot stay oversized.
    """
    if kind in _ATOMIC:
        return [(start, end, kind)]
    pieces: list[tuple[int, int, str]] = []
    cursor = start
    while cursor < end:
        limit = _prefix_limit(text, cursor, end, target, count)
        if limit == end:
            pieces.append((cursor, end, kind if cursor == start else "passage"))
            break
        if limit <= cursor:
            limit = min(end, cursor + 1)
        region = text[cursor:limit]
        cut = None
        for match in re.finditer(r"(?<=[.!?])\s+|\n", region):
            cut = cursor + match.end()
        if cut is None or cut <= cursor:
            space = text.rfind(" ", cursor + 1, limit)
            cut = space + 1 if space > cursor else limit
        if cut <= cursor:
            cut = min(end, cursor + 1)
        pieces.append((cursor, cut, "passage"))
        cursor = cut
    return pieces


def _blocks(
    text: str,
    start: int,
    end: int,
    *,
    target_tokens: int,
    token_count: Callable[[str], int],
) -> list[tuple[int, int, str]]:
    cuts = [
        start,
        *(start + match.end() for match in re.finditer(r"\n\s*\n", text[start:end])),
        end,
    ]
    raw = [(a, b) for a, b in zip(cuts, cuts[1:], strict=False) if a < b]
    result: list[tuple[int, int, str]] = []
    protected: tuple[int, str] | None = None
    for a, b in raw:
        block = text[a:b]
        if protected is None and (
            _PROOF_START.search(block) or _EXAMPLE_START.search(block)
        ):
            kind = "proof" if _PROOF_START.search(block) else "example"
            if (
                kind == "proof"
                and result
                and _STATEMENT.search(text[result[-1][0] : a])
            ):
                a = result.pop()[0]
            protected = (a, kind)
        if protected is not None:
            if _PROOF_END.search(block) or _EXAMPLE_END.search(block) or b == end:
                result.append((protected[0], b, protected[1]))
                protected = None
        else:
            kind = (
                "table"
                if _TABLE.search(block)
                else "list"
                if _LIST.search(block)
                else "equation"
                if _EQUATION.search(block)
                else "passage"
            )
            if result:
                previous_start, _, previous_kind = result[-1]
                previous_text = text[previous_start:a].rstrip()
                # A table caption ("Table 2.2 …") before a table, or a
                # "Source:/Note:" line after one, belongs with the table
                # (R5-NEW-m). They are small, so the merge may pass the token
                # target by the caption or note size only.
                caption_for_table = kind == "table" and _is_table_caption(previous_text)
                note_after_table = previous_kind == "table" and _is_table_note(block)
                attached = (
                    caption_for_table
                    or note_after_table
                    or (
                        kind in {"list", "table"}
                        and (previous_text.endswith(":") or previous_kind == kind)
                    )
                    or (previous_kind == "equation" and _DEFINITION.search(block))
                )
                if attached and (
                    caption_for_table
                    or note_after_table
                    or token_count(text[previous_start:b]) <= target_tokens
                ):
                    result[-1] = (
                        previous_start,
                        b,
                        previous_kind if kind == "passage" else kind,
                    )
                    continue
            result.append((a, b, kind))
    return result


def _absorb_thin(
    text: str,
    blocks: list[tuple[int, int, str, int | None]],
    minimum: int,
    target: int,
    count: Callable[[str], int],
    breaks: Sequence[int],
) -> list[tuple[int, int, str, int | None]]:
    """Pull a heading fragment or blank into the next real block.

    A thin tail with nothing after it extends the previous block. The
    extension is only the thin text, so it may pass the token target by
    that much rather than leaving a fragment passage behind.
    """
    if minimum <= 0:
        return blocks
    result: list[tuple[int, int, str, int | None]] = []
    index = 0
    while index < len(blocks):
        start, end, kind, owner = blocks[index]
        if not is_thin(text[start:end], minimum):
            result.append(blocks[index])
            index += 1
            continue
        absorbed_end = end
        absorbed_kind = kind
        nxt = index + 1
        while nxt < len(blocks):
            _n_start, n_end, n_kind, n_owner = blocks[nxt]
            # A proof or table already starts where its claim starts.
            # Pulling a heading into it would move that start.
            if n_kind in _ATOMIC or n_owner != owner or _crosses(start, n_end, breaks):
                break
            absorbed_end = n_end
            absorbed_kind = n_kind
            nxt += 1
            if not is_thin(text[start:absorbed_end], minimum):
                break
        if nxt == index + 1:
            if (
                result
                and result[-1][3] == owner
                and not _crosses(result[-1][0], end, breaks)
            ):
                prev_start, _, prev_kind, prev_owner = result[-1]
                result[-1] = (prev_start, end, prev_kind, prev_owner)
            else:
                result.append(blocks[index])
            index += 1
            continue
        for piece_start, piece_end, piece_kind in _split_oversized(
            text, start, absorbed_end, absorbed_kind, target, count
        ):
            result.append((piece_start, piece_end, piece_kind, owner))
        index = nxt
    return result


def _layout(
    text: str,
    policy: PassagePolicy,
    parents: tuple[ContainerSpan, ...],
    breaks: tuple[int, ...],
    count: Callable[[str], int],
) -> tuple[list[tuple[int, int, str, int | None]], set[int]]:
    """Paragraph blocks, and the boundaries that may merge semantically.

    A page, container, or typed block boundary is fixed by structure; only
    a passage/passage boundary inside one container and one page can be
    decided by similarity. Shared with the benchmark that calibrates the
    lexical cascade, so an experiment cannot drift from the shipping path.
    """
    cuts = sorted(
        {
            0,
            len(text),
            *breaks,
            *(c.start for c in parents),
            *(c.end for c in parents),
        }
    )
    blocks: list[tuple[int, int, str, int | None]] = []
    for start, end in zip(cuts, cuts[1:], strict=False):
        owner = next(
            (
                i
                for i in reversed(range(len(parents)))
                if parents[i].start <= start < parents[i].end
            ),
            None,
        )
        for block_start, block_end, kind in _blocks(
            text, start, end, target_tokens=policy.target_tokens, token_count=count
        ):
            blocks.extend(
                (piece_start, piece_end, piece_kind, owner)
                for piece_start, piece_end, piece_kind in _split_oversized(
                    text, block_start, block_end, kind, policy.target_tokens, count
                )
            )
    blocks = _absorb_thin(
        text, blocks, policy.min_alnum_chars, policy.target_tokens, count, breaks
    )
    candidates: set[int] = set()
    if policy.semantic_enabled:
        for i, (left, right) in enumerate(zip(blocks, blocks[1:], strict=False), 1):
            # Page, container, and typed block boundaries cannot merge.
            if (
                left[2] == right[2] == "passage"
                and left[3] == right[3]
                and not _crosses(left[0], right[1], breaks)
            ):
                candidates.add(i)
    return blocks, candidates


def _edge(
    text: str,
    block: tuple[int, int, str, int | None],
    *,
    last: bool,
    policy: PassagePolicy,
    count: Callable[[str], int],
) -> str:
    """The block's first or last search window: what a reader of the
    boundary sees on each side of it."""
    a, b, _, _ = block
    value = text[a:b]
    bounded = windows(value, policy.search_window_tokens, 0, token_count=count)
    if not bounded:
        return value
    start, end = bounded[-1] if last else bounded[0]
    return value[start:end]


def segment(
    text: str,
    policy: PassagePolicy,
    *,
    encode: Callable[[list[str]], ArrayLike] | None = None,
    screen: Callable[[list[str]], ArrayLike] | None = None,
    token_count: Callable[[str], int] | None = None,
    structure: tuple[ContainerSpan, ...] | None = None,
    page_breaks: Sequence[int] | None = None,
) -> Segmentation:
    if not text.strip():
        return Segmentation((), (), False)
    count = token_count or (lambda value: len(value.encode("utf-8")) + 2)
    parents = structure if structure is not None else containers(text)
    breaks = tuple(
        sorted({point for point in (page_breaks or ()) if 0 < point < len(text)})
    )
    blocks, candidates = _layout(text, policy, parents, breaks, count)
    similarities: dict[int, float] = {}
    vectors: dict[str, np.ndarray] = {}

    def edge(index: int, last: bool) -> str:
        return _edge(text, blocks[index], last=last, policy=policy, count=count)

    screen_vectors: dict[str, np.ndarray] = {}

    def screen_score(i: int) -> float:
        """Cosine from the small screen encoder. Its vectors are kept in a
        separate cache: a 384-dim MiniLM vector cannot stand in for a
        768-dim search vector."""
        assert screen is not None
        pair = (edge(i - 1, last=True), edge(i, last=False))
        missing = [
            value for value in dict.fromkeys(pair) if value not in screen_vectors
        ]
        if missing:
            found = np.asarray(screen(missing), dtype=float)
            if (
                found.ndim != 2
                or len(found) != len(missing)
                or not np.isfinite(found).all()
            ):
                raise ValueError("invalid boundary screen vectors")
            norms = np.linalg.norm(found, axis=1)
            if (norms <= 0).any():
                raise ValueError("empty boundary screen vectors")
            screen_vectors.update(zip(missing, found / norms[:, None], strict=True))
        return float(screen_vectors[pair[0]] @ screen_vectors[pair[1]])

    def prefetch_screen() -> None:
        """Encode every candidate boundary's edge windows in a few calls.

        The screen model is small but a one-pair call still pays a fixed
        dispatch cost, and DirectML made 1,200 such calls slower than the
        full model it was meant to replace. Edge text depends only on the
        blocks, not on merge state, so batching them is behavior-preserving.
        """
        assert screen is not None
        texts = list(
            dict.fromkeys(
                value
                for i in candidates
                for value in (edge(i - 1, last=True), edge(i, last=False))
                if value not in screen_vectors
            )
        )
        for start in range(0, len(texts), PREFETCH_SCREEN):
            missing = texts[start : start + PREFETCH_SCREEN]
            found = np.asarray(screen(missing), dtype=float)
            if (
                found.ndim != 2
                or len(found) != len(missing)
                or not np.isfinite(found).all()
            ):
                raise ValueError("invalid boundary screen vectors")
            norms = np.linalg.norm(found, axis=1)
            if (norms <= 0).any():
                raise ValueError("empty boundary screen vectors")
            screen_vectors.update(zip(missing, found / norms[:, None], strict=True))

    def similarity(i: int) -> float:
        """Cosine of the windows on either side of boundary i, encoded only
        when the merge loop asks: a boundary that cannot merge anyway (too
        large together, or cut by structure) never needs it. A block that
        merges with neither neighbor is then encoded once, as its own search
        window. Encoding every boundary up front sent a long document's
        text through the encoder twice once the window cache filled.

        The small screen runs first. A score above its (model-specific)
        threshold means the two sides are clearly continuous, so the full
        comparison is skipped; anything else still gets the full model. If
        the optional screen cannot load, the full model decides every
        boundary as before."""
        nonlocal screen
        if screen is not None:
            try:
                if screen_score(i) >= policy.boundary_screen_similarity:
                    similarities[i] = 1.0
                    return 1.0
            except Exception:  # noqa: BLE001 - optional accelerator path
                screen = None
        assert encode is not None
        pair = (edge(i - 1, last=True), edge(i, last=False))
        missing = list(dict.fromkeys(value for value in pair if value not in vectors))
        if missing:
            found = np.asarray(encode(missing), dtype=float)
            if (
                found.ndim != 2
                or len(found) != len(missing)
                or not np.isfinite(found).all()
            ):
                raise ValueError("invalid boundary vectors")
            norms = np.linalg.norm(found, axis=1)
            if (norms <= 0).any():
                raise ValueError("empty boundary vectors")
            vectors.update(zip(missing, found / norms[:, None], strict=True))
        score = float(vectors[pair[0]] @ vectors[pair[1]])
        similarities[i] = score
        return score

    def merged(compare: Callable[[int], float] | None) -> list[PassageSpan]:
        passages: list[PassageSpan] = []
        for i, (start, end, kind, owner) in enumerate(blocks):
            if not passages:
                passages.append(PassageSpan(start, end, owner, kind, "structure"))
                continue
            previous = passages[-1]
            fits = (
                previous.container_index == owner
                and previous.kind == kind == "passage"
                and not _crosses(previous.start, end, breaks)
                and count(text[previous.start : end]) <= policy.target_tokens
            )
            score = compare(i) if fits and compare and i in candidates else None
            continuous = score is None or score >= policy.boundary_similarity
            if fits and continuous:
                passages[-1] = PassageSpan(
                    previous.start, end, owner, kind, previous.boundary
                )
            else:
                reason = "semantic" if score is not None else "structure"
                passages.append(PassageSpan(start, end, owner, kind, reason))
        return passages

    if screen is not None and candidates and encode:
        try:
            prefetch_screen()
        except Exception:  # noqa: BLE001 - optional accelerator path
            # The full model still decides every boundary. Do not fail the
            # source (or emit a warning) because an optional model is absent.
            screen = None

    warning = None
    try:
        passages = merged(similarity if candidates and encode else None)
    except Exception as exc:
        # Decide every boundary the same way: by structure and size alone.
        warning = f"semantic boundaries unavailable: {type(exc).__name__}"
        similarities.clear()
        passages = merged(None)
    return Segmentation(parents, tuple(passages), bool(similarities), warning)


def windows(
    text: str,
    max_tokens: int,
    overlap_tokens: int,
    *,
    token_count: Callable[[str], int] | None = None,
    max_windows: int | None = None,
) -> tuple[tuple[int, int], ...]:
    if not text:
        return ()
    if not 0 <= overlap_tokens < max_tokens:
        raise ValueError("window overlap must be smaller than its window")
    count = token_count or (lambda value: len(value.encode("utf-8")) + 2)
    result: list[tuple[int, int]] = []
    start = 0
    while start < len(text):
        end = _prefix_limit(text, start, len(text), max_tokens, count)
        if end == start:
            raise ValueError("one character exceeds the search-window token budget")
        if end < len(text):
            space = text.rfind(" ", start, end)
            if space > start:
                end = space + 1
        result.append((start, end))
        if end == len(text) or (max_windows is not None and len(result) >= max_windows):
            break
        overlap_start = end
        while (
            overlap_start > start
            and count(text[overlap_start - 1 : end]) <= overlap_tokens
        ):
            overlap_start -= 1
        start = max(start + 1, overlap_start)
    return tuple(result)
