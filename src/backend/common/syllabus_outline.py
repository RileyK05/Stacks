"""Match a syllabus's course outline to the course's source files.

A course outline lists readings under week headings:

    Week 3 (Sep 9) - War and the Creation of U.S. Latinidad
    • Gutiérrez, David G. (1995) Walls and Mirrors ... pp. 13-38.

and the reading arrives as ``Gutierrez_1995_p13-38.pdf`` with no week in its
name. An entry matches a file when the entry's first-author surname is a
whole run of the filename's name tokens and the years agree. When one file
matches entries in several weeks (an author read twice, a book read in
parts), page or chapter ranges decide. A file the outline cannot place
precisely (a textbook assigned in most weeks) gets nothing: a wrong week
filters a reading out of a question, which is worse than no week.

Pure functions; `source_weeks.refresh_syllabus_weeks` reads and stores.
"""

from __future__ import annotations

import re
import unicodedata
from collections.abc import Mapping
from dataclasses import dataclass
from uuid import UUID

# More weeks than this for one file means the outline does not place it.
MAX_WEEKS_PER_SOURCE = 3
# Overlap needed, as a share of the smaller of the two ranges.
MIN_RANGE_OVERLAP = 0.5
# A range wider than this is not a page or chapter range (a misread year).
_MAX_RANGE_SPAN = 2000

_WEEK_HEADING = re.compile(r"(?im)^[ \t]*week[ \t]+(\d{1,2})\b")
_BULLET = re.compile(r"[••▪●‣⁃]")
# The first author's surname: one to three name words, then a comma, an
# opening parenthesis or "and". "No Class on Sep 7" and "September 30:
# FIRST EXAMINATION" do not fit and are not entries.
_SURNAME = re.compile(
    r"^\s*([^\W\d_][\w'’\-]*(?:\s+[^\W\d_][\w'’\-]*){0,2}?)\s*(?:,|\(|\band\b)"
)
_YEAR = re.compile(r"\((\d{4})[a-z]?\)")
_NUMBER_LIST = r"(\d+(?:\s*[-–]\s*\d+)?(?:\s*(?:,|&|\band\b)\s*\d+(?:\s*[-–]\s*\d+)?)*)"
_ENTRY_PAGES = re.compile(r"(?i)\bpp?\.\s*" + _NUMBER_LIST)
_ENTRY_CHAPTERS = re.compile(r"(?i)\bch(?:apters?|s)?\.?\s*" + _NUMBER_LIST)

_FILE_PAGES = re.compile(r"(?i)(?<![a-z])pp?(\d+(?:-\d+)?(?:_\d+(?:-\d+)?)*)")
_FILE_CHAPTERS = re.compile(r"(?i)(?<![a-z])ch(?:apters?|s)?[\s._-]*(\d+(?:[-_]\d+)*)")
_FILE_YEAR = re.compile(r"(?<!\d)((?:19|20)\d{2})(?!\d)")
_CAMEL = re.compile(r"(?<=[a-z])(?=[A-Z])")


@dataclass(frozen=True)
class OutlineEntry:
    week: int
    surname: str
    year: int | None
    pages: frozenset[int]
    chapters: frozenset[int]


@dataclass(frozen=True)
class _FileName:
    tokens: tuple[str, ...]
    years: frozenset[int]
    pages: frozenset[int]
    chapters: frozenset[int]


def fold(text: str) -> str:
    """Lowercase ASCII letters and digits only: accents and punctuation
    differ between a citation and a filename ("Valerio-Jiménez" vs
    "ValerioJimenez")."""
    decomposed = unicodedata.normalize("NFKD", text)
    return "".join(
        char for char in decomposed.casefold() if char.isascii() and char.isalnum()
    )


def _numbers(expression: str, list_separator: str) -> frozenset[int]:
    found: set[int] = set()
    for part in re.split(list_separator, expression):
        bounds = [int(value) for value in re.findall(r"\d+", part)[:2]]
        if not bounds:
            continue
        low, high = min(bounds), max(bounds)
        if high - low > _MAX_RANGE_SPAN:
            continue
        found.update(range(low, high + 1))
    return frozenset(found)


def parse_outline(text: str) -> list[OutlineEntry]:
    """Every reading entry under a "Week N" heading. Text before the first
    heading (the course description, policies) is not an outline."""
    headings = list(_WEEK_HEADING.finditer(text))
    entries: list[OutlineEntry] = []
    for index, heading in enumerate(headings):
        week = int(heading.group(1))
        if not 1 <= week <= 52:
            continue
        end = headings[index + 1].start() if index + 1 < len(headings) else len(text)
        body = text[heading.end() : end]
        pieces = _BULLET.split(body)[1:] if _BULLET.search(body) else body.splitlines()
        for piece in pieces:
            entry = " ".join(piece.split())
            surname = _SURNAME.match(entry)
            if surname is None:
                continue
            year = _YEAR.search(entry)
            pages: set[int] = set()
            for match in _ENTRY_PAGES.finditer(entry):
                pages |= _numbers(match.group(1), r",|&|\band\b")
            chapters: set[int] = set()
            for match in _ENTRY_CHAPTERS.finditer(entry):
                chapters |= _numbers(match.group(1), r",|&|\band\b")
            entries.append(
                OutlineEntry(
                    week=week,
                    surname=surname.group(1),
                    year=int(year.group(1)) if year else None,
                    pages=frozenset(pages),
                    chapters=frozenset(chapters),
                )
            )
    return entries


def _filename(name: str) -> _FileName:
    stem = name.rsplit(".", 1)[0] if "." in name else name
    pages: set[int] = set()
    chapters: set[int] = set()
    for match in _FILE_PAGES.finditer(stem):
        pages |= _numbers(match.group(1), r"_")
    for match in _FILE_CHAPTERS.finditer(stem):
        chapters |= _numbers(match.group(1), r"_")
    # Years are read after the page and chapter numbers are removed, so
    # "p1999-2001" is not a year.
    plain = _FILE_CHAPTERS.sub(" ", _FILE_PAGES.sub(" ", stem))
    years = frozenset(int(year) for year in _FILE_YEAR.findall(plain))
    words = [
        word
        for chunk in re.split(r"[^A-Za-z0-9À-ÿ]+", plain)
        for word in _CAMEL.split(chunk)
    ]
    tokens = tuple(folded for word in words if (folded := fold(word)))
    return _FileName(tokens, years, frozenset(pages), frozenset(chapters))


def _names(entry: OutlineEntry, name: _FileName) -> bool:
    return names_run(fold(entry.surname), name.tokens)


def names_run(surname: str, tokens: tuple[str, ...]) -> bool:
    """The folded surname must be a whole run of name tokens: "Mora" is not
    "Morales", and "Gonzalez" is not "Gonzales"."""
    if not surname:
        return False
    for start in range(len(tokens)):
        joined = ""
        for token in tokens[start:]:
            joined += token
            if joined == surname:
                return True
            if len(joined) >= len(surname):
                break
    return False


# Filename words that describe the file, not who wrote it.
_NOT_AUTHOR = frozenset(
    {
        "week",
        "wk",
        "lecture",
        "lec",
        "slides",
        "slide",
        "notes",
        "reading",
        "readings",
        "chapter",
        "part",
        "syllabus",
        "final",
        "draft",
        "copy",
        "scan",
        "scanned",
        "excerpt",
        "handout",
        "et",
        "al",
        "etal",
        "jan",
        "feb",
        "mar",
        "apr",
        "may",
        "jun",
        "jul",
        "aug",
        "sep",
        "sept",
        "oct",
        "nov",
        "dec",
    }
)


def author_tokens(filename: str) -> tuple[str, ...]:
    """The name words a reading's filename starts with, before its first
    number: "DeLucaDeLaVega_2015_p75-96.pdf" gives de, luca, de, la, vega.
    A filename that starts with a number names no author."""
    leading: list[str] = []
    for token in _filename(filename).tokens:
        if any(char.isdigit() for char in token):
            break
        leading.append(token)
    return tuple(token for token in leading if token not in _NOT_AUTHOR)


def _overlap(entry: OutlineEntry, name: _FileName) -> float | None:
    """Shared pages (or chapters) as a share of the smaller range. None
    when the two do not cite the same kind of range."""
    for mine, theirs in ((name.pages, entry.pages), (name.chapters, entry.chapters)):
        if mine and theirs:
            return len(mine & theirs) / min(len(mine), len(theirs))
    return None


def match_sources(
    entries: list[OutlineEntry], filenames: Mapping[UUID, str]
) -> dict[UUID, tuple[int, ...]]:
    """The outline weeks for each file it places precisely."""
    matched: dict[UUID, tuple[int, ...]] = {}
    for source_id, filename in filenames.items():
        name = _filename(filename)
        candidates = [
            entry
            for entry in entries
            if _names(entry, name)
            and (entry.year is None or not name.years or entry.year in name.years)
        ]
        if not candidates:
            continue
        scored = [(entry, _overlap(entry, name)) for entry in candidates]
        if any(score for _, score in scored):
            chosen = [
                entry
                for entry, score in scored
                if score is not None and score >= MIN_RANGE_OVERLAP
            ]
        else:
            chosen = candidates
        weeks = tuple(sorted({entry.week for entry in chosen}))
        if weeks and len(weeks) <= MAX_WEEKS_PER_SOURCE:
            matched[source_id] = weeks
    return matched
