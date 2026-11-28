"""Explicit-address routing for retrieval (plan-score-retrieval.md Phase 1).

A question that names a numbered thing in the material ("Table 2.2") or a
week ("Week 3", "Weeks 1-5") can be routed: the label becomes an FTS phrase
that pins the exact passage, and a week becomes a source filter. This is the
fix for STK-025/044, STK-039 and R5-NEW-p. Pure functions except
`source_weeks`, which reads each source's placed weeks.
"""

from __future__ import annotations

import functools
import re
import unicodedata
from collections.abc import Collection
from dataclasses import dataclass
from pathlib import PurePath
from uuid import UUID

from src.backend.common import source_weeks as stored_weeks
from src.backend.common import syllabus_outline
from src.backend.common.db import Connection
from src.backend.common.queries import get
from src.backend.common.schemas.base import SourceType
from src.backend.retrieval.config import RoutePolicy, load_route_policy

_KIND_ALIASES = {"fig": "figure", "eq": "equation"}
_LABEL = re.compile(r"\b([A-Za-z]+)\.?\s+(\d+(?:\.\d+)*[a-z]?)\b")
# "week" must be followed by its number, and a count before it ("2 weeks")
# is a duration, not an address. A list ("1, 2 and 3", "1 & 2", "3 and 4")
# keeps every number; a bare "and" without a number does not (R6-NEW-j).
_WEEK_MENTION = re.compile(
    r"(?<!\d\s)\b(?:weeks?|wk)\s*\.?\s*"
    r"(\d{1,2}"
    r"(?:\s*(?:-|–|—|to|through|thru)\s*\d{1,2})?"
    r"(?:\s*(?:,|&|and)\s*\d{1,2})*)",
    re.IGNORECASE,
)
_WEEK_RANGE_MARK = re.compile(r"(?i)\d\s*(?:-|–|—|to|through|thru)\s*\d")
_PHRASE_TOKEN = re.compile(r"[a-z0-9]+")
_WORD = re.compile(r"[^\W\d_]+")
_CAMEL_PART = re.compile(r"[A-Z]?[a-z]+|[A-Z]+(?![a-z])")


# Words that name a kind of source. Readings are the textbook and notes
# types: auto-typing files most uploaded readings as notes (STK-018).
_SOURCE_KINDS: dict[str, frozenset[str]] = {
    "readings": frozenset({"textbook", "notes"}),
    "slides": frozenset({"slides"}),
}
_KIND_WORD = {
    # Singular "reading" is a verb as often as a noun ("I am reading about
    # it"), so it needs a determiner or an author's name in front of it.
    "readings": (
        r"readings|articles?"
        r"|(?:the|this|that|a|an|each|assigned|(?-i:[A-Z][\w'’-]+))\s+reading"
    ),
    "slides": r"(?:lecture\s+)?slides?|slide\s*decks?|lectures?|powerpoints?",
}
_KIND_MENTION = {
    kind: re.compile(rf"(?i)\b(?:{words})\b") for kind, words in _KIND_WORD.items()
}
# "not the lecture", "except the slides", "other than the readings".
_KIND_NEGATED = {
    kind: re.compile(
        r"(?i)\b(?:not|except|excluding|without|other\s+than|rather\s+than)"
        rf"\s+(?:(?:the|from|in|any|my|our)\s+){{0,2}}(?:{words})\b"
    )
    for kind, words in _KIND_WORD.items()
}
# The vocabulary of _KIND_WORD, for callers that check a topic is nothing
# but an address ("quiz on the Week 2 readings").
KIND_TOKENS = frozenset(
    {
        "reading",
        "readings",
        "article",
        "articles",
        "slide",
        "slides",
        "deck",
        "decks",
        "lecture",
        "lectures",
        "powerpoint",
        "powerpoints",
    }
)
_ALL_TYPES = frozenset(source_type.value for source_type in SourceType)

# An author is named where a work is ("the Fraga reading", "Torres and
# Sanchez readings", "Fraga argues"), as a possessive ("Fraga's"), or after
# "by", "from", "according to" or "does". A capitalized topic ("what did
# Cesar Chavez do?") is not an author mention, so it does not narrow the
# search to a reading that happens to share the name.
_NAME = r"[^\W\d_][\w'’-]*"
_NAME_LIST = rf"{_NAME}(?:\s*(?:,|&|\band\b)\s*{_NAME})*"
_WORK_WORD = (
    r"reading|readings|article|articles|chapter|chapters|piece|paper|text|book"
    r"|excerpt|report|study|argument|argues|argued|says|said|writes|wrote"
    r"|claims|claimed|finds|found|means|meant|thinks|suggests|describes"
    r"|argue|say|write|claim|find|mean|think|suggest|describe|show|shows"
)
_NAME_MENTIONS = (
    re.compile(rf"(?i)\b({_NAME_LIST})(?:\s+et\s+al\.?)?\s+(?:{_WORK_WORD})\b"),
    re.compile(rf"(?i)\b({_NAME})['’]s\b"),
    re.compile(rf"(?i)\b(?:by|from|according\s+to|per|does|did)\s+({_NAME_LIST})"),
)
_NAME_SEPARATOR = re.compile(r"(?i)\s*(?:,|&|\band\b)\s*")
_NOT_A_NAME = frozenset(
    {
        "the",
        "this",
        "that",
        "these",
        "those",
        "each",
        "every",
        "any",
        "some",
        "our",
        "my",
        "your",
        "his",
        "her",
        "their",
        "its",
        "which",
        "what",
        "whose",
        "who",
        "assigned",
        "first",
        "second",
        "third",
        "last",
        "next",
        "previous",
        "other",
        "same",
        "whole",
        "entire",
        "week",
        "weeks",
        "it",
        "she",
        "he",
        "they",
        "you",
        "one",
        "author",
        "authors",
        "professor",
        "lecture",
        "lectures",
        "slides",
        "syllabus",
        "course",
        "class",
    }
)
# "How does Fraga compare with the other readings?" is about more than
# Fraga; so is a question that also asks about the lecture.
_BEYOND_NAMES = re.compile(
    r"(?i)\b(?:other|others|rest\s+of|everyone\s+else|all\s+(?:the\s+)?readings)\b"
)
_NAME_TYPES = _ALL_TYPES - {SourceType.SLIDES.value, SourceType.SYLLABUS.value}


@dataclass(frozen=True)
class Addresses:
    labels: tuple[str, ...]
    weeks: tuple[int, ...]
    # The source types a named kind limits the search to ("the Week 4
    # readings"); None when no kind is named, or both are.
    source_types: frozenset[str] | None = None
    # Folded names mentioned as authors ("the Fraga reading"). Only a name
    # that matches a reading's filename narrows anything (`name_sources`).
    names: tuple[str, ...] = ()

    def empty(self) -> bool:
        """No label or week. A kind alone ("what about the readings?") is
        not self-contained: it still needs the chat's subject."""
        return not self.labels and not self.weeks


def source_types_named(text: str) -> frozenset[str] | None:
    """The source types a question limits itself to. Naming both kinds
    ("compare the reading with the lecture") limits nothing; a negated kind
    ("the reading, not the lecture") is excluded."""
    negated = {kind for kind, pattern in _KIND_NEGATED.items() if pattern.search(text)}
    named = {
        kind
        for kind, pattern in _KIND_MENTION.items()
        if kind not in negated and pattern.search(text)
    }
    if len(named) == 1:
        return _SOURCE_KINDS[next(iter(named))]
    if not named and negated:
        excluded = frozenset().union(*(_SOURCE_KINDS[kind] for kind in negated))
        return _ALL_TYPES - excluded
    return None


def parse_addresses(text: str, policy: RoutePolicy | None = None) -> Addresses:
    """Explicit references in a question: normalized labels ("table 2.2")
    and week numbers (a range expands). Nothing found gives an empty result."""
    policy = policy or load_route_policy()
    kinds = {kind.casefold() for kind in policy.label_kinds}
    labels: list[str] = []
    for match in _LABEL.finditer(text):
        kind = _KIND_ALIASES.get(match.group(1).casefold(), match.group(1).casefold())
        if kind not in kinds:
            continue
        label = f"{kind} {match.group(2).casefold()}"
        if label not in labels:
            labels.append(label)
    weeks: list[int] = []
    for match in _WEEK_MENTION.finditer(text):
        for week in _expand_weeks(match.group(1)):
            if week not in weeks:
                weeks.append(week)
    return Addresses(
        tuple(labels),
        tuple(sorted(weeks)),
        source_types_named(text),
        names_mentioned(text),
    )


def names_mentioned(text: str) -> tuple[str, ...]:
    """Folded names the question mentions as authors, in order. Empty when
    the question also reaches past them (the other readings, the lecture)."""
    if _BEYOND_NAMES.search(text) or (
        _KIND_MENTION["slides"].search(text)
        and not _KIND_NEGATED["slides"].search(text)
    ):
        return ()
    names: list[str] = []
    for pattern in _NAME_MENTIONS:
        for match in pattern.finditer(text):
            for word in _NAME_SEPARATOR.split(match.group(1)):
                word = re.sub(r"['’]s$", "", word.strip())
                if word.casefold() in _NOT_A_NAME:
                    continue
                folded = syllabus_outline.fold(word)
                if len(folded) >= 3 and folded not in names:
                    names.append(folded)
    return tuple(names)


def _expand_weeks(expression: str) -> list[int]:
    numbers = [int(number) for number in re.findall(r"\d{1,2}", expression)]
    if (
        len(numbers) >= 2
        and _WEEK_RANGE_MARK.search(expression)
        and "," not in expression
        and "&" not in expression
    ):
        low, high = sorted(numbers[:2])
        numbers = list(range(low, high + 1)) + numbers[2:]
    return [week for week in numbers if 1 <= week <= 52]


def week_sources(
    conn: Connection,
    course_id: UUID,
    weeks: tuple[int, ...] | list[int],
    source_ids: Collection[UUID] | None = None,
    *,
    include_unplaced: bool = False,
) -> tuple[UUID, ...] | None:
    """Sources placed in any of `weeks`, narrowed to the caller's selection.
    None when that names nothing, so the caller fails open instead of
    searching an empty course.

    `include_unplaced` also keeps sources no week places at all: a reading
    whose filename names no week ("Gutierrez_1995_p13-38.pdf") may well be
    that week's reading, and dropping it gave a "Weeks 1-3" study guide
    built from the Week 1 slides alone."""
    if not weeks:
        return None
    wanted = set(weeks)
    matched = {
        source_id
        for source_id, placed in source_weeks(conn, course_id).items()
        if (include_unplaced and not placed) or wanted.intersection(placed)
    }
    if source_ids is not None:
        matched &= set(source_ids)
    if not matched:
        return None
    return tuple(matched)


def type_sources(
    conn: Connection,
    course_id: UUID,
    source_types: Collection[str],
    source_ids: Collection[UUID] | None = None,
) -> tuple[UUID, ...] | None:
    """Searchable sources of the named types, narrowed to the caller's
    selection. None when that names nothing, so the caller fails open: a
    course whose readings were all typed "slides" must still be searched."""
    wanted = set(source_types)
    rows = conn.execute(
        get("retrieval", "course_source_types"), {"course_id": course_id}
    ).fetchall()
    matched = {row["source_id"] for row in rows if row["source_type"] in wanted}
    if source_ids is not None:
        matched &= set(source_ids)
    return tuple(matched) if matched else None


def name_sources(
    conn: Connection,
    course_id: UUID,
    names: Collection[str],
    source_ids: Collection[UUID] | None = None,
) -> tuple[tuple[UUID, ...] | None, tuple[str, ...]]:
    """Readings whose filename starts with a mentioned name (a whole run of
    its name words: "Mora" is not "Morales"), narrowed to the caller's
    selection, and the names that matched. None when nothing matches, so
    the caller fails open: most capitalized words are not authors."""
    rows = conn.execute(
        get("retrieval", "course_source_types"), {"course_id": course_id}
    ).fetchall()
    allowed = set(source_ids) if source_ids is not None else None
    matched: set[UUID] = set()
    found: list[str] = []
    for row in rows:
        if row["source_type"] not in _NAME_TYPES:
            continue
        if allowed is not None and row["source_id"] not in allowed:
            continue
        tokens = syllabus_outline.author_tokens(row["filename"])
        for name in names:
            if syllabus_outline.names_run(name, tokens):
                matched.add(row["source_id"])
                if name not in found:
                    found.append(name)
    if not matched:
        return None, ()
    return tuple(matched), tuple(name for name in names if name in found)


def narrow(
    conn: Connection,
    course_id: UUID,
    addresses: Addresses,
    source_ids: Collection[UUID] | None,
    query: str = "",
) -> tuple[tuple[UUID, ...] | None, dict[str, object]]:
    """Apply a question's week, kind, authors and source names to the
    caller's selection. A filter that matches nothing is skipped (fail open),
    and each narrows within the one before, never outside it. Returns the
    selection (None: the whole course) and what was applied, for the trace.

    Author mentions are precise ("the Ortiz reading"); a filename word
    ("Resendez") is the broader net, so a comparison that names two readings
    keeps both."""
    selected = tuple(source_ids) if source_ids is not None else None
    week_filter = kind_filter = author_filter = name_filter = "off"
    authors: tuple[str, ...] = ()
    if addresses.weeks:
        matched = week_sources(
            conn, course_id, addresses.weeks, selected, include_unplaced=True
        )
        week_filter = "matched" if matched else "no_match"
        selected = matched or selected
    if addresses.source_types is not None:
        typed = type_sources(conn, course_id, addresses.source_types, selected)
        kind_filter = "matched" if typed else "no_match"
        selected = typed or selected
    if addresses.names:
        named, authors = name_sources(conn, course_id, addresses.names, selected)
        author_filter = "matched" if named else "no_match"
        selected = named or selected
    if query:
        policy = load_route_policy()
        if policy.enabled:
            matched_names = named_sources(query, source_names(conn, course_id, policy))
            if matched_names:
                if selected is not None:
                    matched_names &= set(selected)
                if matched_names:
                    selected = tuple(matched_names)
                    name_filter = "matched"
                else:
                    name_filter = "no_match"
    return selected, {
        "week_filter": week_filter,
        "kinds": sorted(addresses.source_types or ()),
        "kind_filter": kind_filter,
        "authors": list(authors),
        "author_filter": author_filter,
        "name_filter": name_filter,
    }


def label_phrase(label: str) -> str:
    """One FTS5 phrase for a label, tokenized the way the index is: single
    characters are kept and the tokens stay adjacent ("Table 2.2" ->
    '"table 2 2"'), and the phrase does not match "Table 2.20"."""
    tokens = _PHRASE_TOKEN.findall(label.casefold())
    return '"' + " ".join(tokens) + '"' if tokens else ""


def source_weeks(conn: Connection, course_id: UUID) -> dict[UUID, tuple[int, ...]]:
    """Each searchable source's weeks: set by hand, named in the filename,
    or matched from the syllabus outline (`common.source_weeks`). Empty when
    nothing places the source in a week."""
    return {
        source_id: placed.weeks
        for source_id, placed in stored_weeks.course_weeks(
            conn, course_id, indexed_only=True
        ).items()
    }


def _fold(text: str) -> str:
    """Case- and accent-insensitive form: "Reséndez" and "resendez" match."""
    decomposed = unicodedata.normalize("NFKD", text)
    return "".join(c for c in decomposed if not unicodedata.combining(c)).casefold()


def filename_names(filename: str, policy: RoutePolicy | None = None) -> frozenset[str]:
    """The words a student might name a source by: the filename stem's
    words and their camel-case parts ("GarciaSanchez_2021_Ch2" -> garcia,
    sanchez, garciasanchez), minus short and generic words."""
    policy = policy or load_route_policy()
    return _filename_names(filename, policy.name_min_chars, policy.name_stopwords)


@functools.lru_cache(maxsize=4096)
def _filename_names(
    filename: str, min_chars: int, stopwords: tuple[str, ...]
) -> frozenset[str]:
    # Cached: every message asked for every source's names (1,060 parses
    # for two messages in a 100-file course).
    stop = {_fold(word) for word in stopwords}
    names: set[str] = set()
    for word in _WORD.findall(PurePath(filename).stem):
        for part in (word, *_CAMEL_PART.findall(word)):
            folded = _fold(part)
            if len(folded) >= min_chars and folded not in stop:
                names.add(folded)
    return frozenset(names)


def named_sources(text: str, names: dict[UUID, frozenset[str]]) -> set[UUID]:
    """The sources whose filename words appear as whole words in `text`."""
    words = {_fold(word) for word in _WORD.findall(text)}
    return {source_id for source_id, own in names.items() if own & words}


def source_names(
    conn: Connection, course_id: UUID, policy: RoutePolicy | None = None
) -> dict[UUID, frozenset[str]]:
    rows = conn.execute(
        get("retrieval", "course_source_filenames"), {"course_id": course_id}
    ).fetchall()
    return {
        row["source_id"]: filename_names(row["filename"] or "", policy) for row in rows
    }
