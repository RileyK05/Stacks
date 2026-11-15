"""Read a course's graded work out of its syllabus.

A syllabus states assessments in a few shapes:

    Final grade:                     Course outline:
    First Examination 20% (Sep 30)   • September 30: FIRST EXAMINATION (In Person)
    Quizzes | 10%                    Final Examination: December 14 at 11:30AM
    Participation (15%)              Response paper due Oct 3

A grade breakdown (two or more "title  weight%" lines) gives each
assessment and its weight; a dated line gives its date and time and is
matched to the breakdown by normalized title ("First Examination" is
"FIRST EXAMINATION" is "Exam 1"). A dated line with nothing to match
becomes its own, unweighted assessment, but only when its title names
graded work: "No Class on November 9" and "Exam review session" are not.

Dates rarely carry a year, so the term decides it: "Fall 2026" in the text,
a term code in the filename ("Syllabus_F26"), or the upload date. A fall
course's January date is the next year.

Pure functions; `assessments.refresh_syllabus_assessments` reads and stores.
"""

from __future__ import annotations

import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field, replace
from datetime import date
from typing import Literal
from uuid import UUID

Kind = Literal[
    "exam",
    "quiz",
    "paper",
    "project",
    "presentation",
    "assignment",
    "participation",
    "other",
]
Season = Literal["fall", "spring", "summer", "winter"]

# A title longer than this is a sentence that mentions a percentage.
_MAX_TITLE_WORDS = 8
_MONTHS = {
    "jan": 1,
    "feb": 2,
    "mar": 3,
    "apr": 4,
    "may": 5,
    "jun": 6,
    "jul": 7,
    "aug": 8,
    "sep": 9,
    "oct": 10,
    "nov": 11,
    "dec": 12,
}
_MONTH = (
    r"(?:jan(?:uary)?|feb(?:ruary)?|mar(?:ch)?|apr(?:il)?|may|june?|july?"
    r"|aug(?:ust)?|sep(?:t(?:ember)?)?|oct(?:ober)?|nov(?:ember)?|dec(?:ember)?)\.?"
)
_WEEKDAY = (
    r"(?:(?:mon|tues?|wed(?:nes)?|thu(?:rs?)?|fri|sat(?:ur)?|sun)(?:day)?\.?,?\s+)"
)
_DATE = (
    rf"(?P<month>{_MONTH})\s+(?P<day>\d{{1,2}})(?:st|nd|rd|th)?"
    r"(?:,?\s+(?P<year>20\d{2}))?"
)
_DATE_ONLY = re.compile(rf"(?i)\b{_WEEKDAY}?{_DATE}\b")
_TIME = re.compile(
    r"(?i)\b(?:at|@|by)\s+(?P<hour>\d{1,2})(?::(?P<minute>\d{2}))?\s*(?P<half>[ap])\.?m\b"
)
_BULLET = r"(?:[•▪●‣⁃*·-]\s*)?"
# "First Examination 20% (Sep 30)", "Quizzes | 10%", "Participation (15%)".
_WEIGHTED = re.compile(
    rf"^\s*{_BULLET}(?P<title>[A-Z][^%|:\n]*?)\s*(?:[:|…–—-]|\.{{2,}})*\s*"
    r"\(?(?P<weight>\d{1,3}(?:\.\d+)?)\s*%\)?(?P<rest>.*)$"
)
# "September 30: FIRST EXAMINATION (In Person)".
_DATE_FIRST = re.compile(
    rf"(?i)^\s*{_BULLET}{_WEEKDAY}?{_DATE}\s*[:–—-]\s*(?P<title>.+)$"
)
# "Final Examination: December 14 at 11:30AM", "Paper 1 due Oct 3".
_TITLE_FIRST = re.compile(
    rf"(?i)^\s*{_BULLET}(?P<title>[a-z][^:\n]{{1,80}}?)"
    rf"\s*(?::|\s(?:is\s+)?due(?:\s+on)?|\s[–—-])\s*{_WEEKDAY}?{_DATE}(?P<rest>.*)$"
)
_LETTER_GRADE = re.compile(r"^\s*[A-F][+-]?(?:\s|\||$)")
_PARENTHESES = re.compile(r"\s*\([^)]*\)?")

# Checked in order: "Final Paper" is a paper and "Final Examination" an exam.
_KIND_WORDS: tuple[tuple[Kind, re.Pattern[str]], ...] = (
    ("participation", re.compile(r"(?i)\b(?:participation|attendance)\b")),
    ("quiz", re.compile(r"(?i)\bquiz(?:zes)?\b")),
    (
        "paper",
        re.compile(r"(?i)\b(?:papers?|essays?|response|reflections?|write-?up)\b"),
    ),
    ("project", re.compile(r"(?i)\bprojects?\b")),
    ("presentation", re.compile(r"(?i)\bpresentations?\b")),
    (
        "assignment",
        re.compile(
            r"(?i)\b(?:assignments?|homework|problem\s+sets?|psets?|labs?|worksheets?)\b"
        ),
    ),
    ("exam", re.compile(r"(?i)\b(?:exam(?:ination)?s?|midterms?|finals?|tests?)\b")),
)
# A dated line that names graded work but is not an assessment.
_NOT_GRADED = re.compile(
    r"(?i)\b(?:review|session|office\s+hours|no\s+class|cancel+ed|holiday|break"
    r"|recess|drop|withdraw|reading\s+day)\b"
)
_KEY_WORD = re.compile(r"[a-z0-9]+")
_KEY_SKIP = frozenset(
    {"the", "a", "an", "of", "in", "on", "and", "for", "to", "our", "your", "my", "due"}
)
_ORDINALS = frozenset({"first", "second", "third", "fourth"})
_KEY_ALIASES = {
    "examination": "exam",
    "examinations": "exam",
    "exams": "exam",
    "midterms": "midterm",
    "papers": "paper",
    "quizzes": "quiz",
    "1": "first",
    "1st": "first",
    "i": "first",
    "one": "first",
    "2": "second",
    "2nd": "second",
    "ii": "second",
    "two": "second",
    "3": "third",
    "3rd": "third",
    "iii": "third",
    "three": "third",
    "4": "fourth",
    "4th": "fourth",
    "iv": "fourth",
    "four": "fourth",
}
_SEASONS: dict[str, Season] = {
    "fall": "fall",
    "autumn": "fall",
    "spring": "spring",
    "summer": "summer",
    "winter": "winter",
}
_TERM_TEXT = re.compile(
    r"(?i)\b(fall|autumn|spring|summer|winter)\s+(?:semester\s+|term\s+|quarter\s+)?(20\d{2})\b"
)
_TERM_CODE = re.compile(r"(?i)(?<![a-z])(fa|sp|su|wi|f|s|w)[\s_-]?(\d{2})(?![\da-z])")
_TERM_CODES: dict[str, Season] = {
    "f": "fall",
    "fa": "fall",
    "s": "spring",
    "sp": "spring",
    "su": "summer",
    "w": "winter",
    "wi": "winter",
}


@dataclass(frozen=True)
class Passage:
    source_id: UUID
    label: str
    text: str


@dataclass(frozen=True)
class Evidence:
    source_id: UUID
    label: str
    text: str


@dataclass(frozen=True)
class Term:
    year: int
    season: Season | None
    # The month the term was read from (the upload's), when no season is known.
    reference_month: int = 8


@dataclass(frozen=True)
class DerivedAssessment:
    key: str
    title: str
    kind: Kind
    due_date: date | None = None
    due_time: str | None = None
    weight: float | None = None
    evidence: tuple[Evidence, ...] = field(default=())


def kind_of(title: str) -> Kind:
    for kind, pattern in _KIND_WORDS:
        if pattern.search(title):
            return kind
    return "other"


def key_of(title: str) -> str:
    """The identity of an assessment's title: "First Examination", "FIRST
    EXAMINATION" and "Exam 1" are the same key."""
    words = {
        _KEY_ALIASES.get(word, word)
        for word in _KEY_WORD.findall(title.casefold())
        if word not in _KEY_SKIP
    }
    return " ".join(sorted(words))


def infer_term(texts: Sequence[str], filenames: Sequence[str], uploaded: date) -> Term:
    """The term the dates belong to: named in the text, coded in a filename,
    or the upload's year."""
    for text in texts:
        found = _TERM_TEXT.search(text)
        if found:
            return Term(int(found.group(2)), _SEASONS[found.group(1).casefold()])
    for filename in filenames:
        stem = filename.rsplit(".", 1)[0]
        for code in _TERM_CODE.finditer(stem):
            season = _TERM_CODES[code.group(1).casefold()]
            return Term(2000 + int(code.group(2)), season)
    return Term(uploaded.year, None, uploaded.month)


def _date(match: re.Match[str], term: Term) -> date | None:
    month = _MONTHS[match.group("month")[:3].casefold()]
    if match.group("year"):
        year = int(match.group("year"))
    else:
        # A fall course's January final, or (with no season known) a
        # syllabus uploaded in autumn whose dates run into spring.
        autumn = term.season == "fall" or (
            term.season is None and term.reference_month >= 7
        )
        year = term.year + 1 if autumn and month <= 6 else term.year
    try:
        return date(year, month, int(match.group("day")))
    except ValueError:
        return None


def _time(text: str) -> str | None:
    found = _TIME.search(text)
    if found is None:
        return None
    afternoon = found.group("half").lower() == "p"
    hour = int(found.group("hour")) % 12 + (12 if afternoon else 0)
    minute = int(found.group("minute") or 0)
    if hour > 23 or minute > 59:
        return None
    return f"{hour:02d}:{minute:02d}"


def _title(raw: str) -> str:
    """Drop notes in parentheses and a trailing place or time, and undo an
    all-caps heading."""
    title = _PARENTHESES.sub("", raw)
    title = re.split(r"(?i)\s(?:at|in)\s|[,;]", title)[0]
    title = " ".join(title.strip(" .:–—-").split())
    title = re.sub(r"(?i)\s+(?:is\s+)?due$", "", title)
    if title.isupper():
        title = title.title()
    return title[:200]


def _weighted(line: str) -> tuple[str, float, str] | None:
    found = _WEIGHTED.match(line)
    if found is None:
        return None
    title = _title(found.group("title"))
    rest = found.group("rest").strip()
    weight = float(found.group("weight"))
    if not title or len(title.split()) > _MAX_TITLE_WORDS or weight > 100:
        return None
    if _LETTER_GRADE.match(rest) or re.search(r"\d\s*[–-]\s*$", found.group("title")):
        return None  # a grading scale: "93 - 100% A"
    if rest and not rest.startswith(("(", "|")):
        return None  # "worth 40% of the grade", "10% per day late"
    return title, weight, rest


def _dated(line: str, term: Term) -> tuple[str, date, str | None] | None:
    for pattern in (_DATE_FIRST, _TITLE_FIRST):
        found = pattern.match(line)
        if found is None:
            continue
        title = _title(found.group("title"))
        when = _date(found, term)
        if (
            not title
            or when is None
            or len(title.split()) > _MAX_TITLE_WORDS
            or kind_of(title) == "other"
            or _NOT_GRADED.search(found.group("title"))
        ):
            return None
        return title, when, _time(line)
    return None


def _lines(passages: Sequence[Passage]) -> list[tuple[Passage, str]]:
    return [
        (passage, line.strip())
        for passage in passages
        for line in passage.text.splitlines()
        if line.strip()
    ]


def related_keys(kinds: Mapping[str, Kind], key: str, kind: Kind) -> list[str]:
    """The keys in `kinds` that name the same assessment as `key`: the same
    key, or one of the same kind whose words contain it or are contained in
    it ("Final" is "Final Examination"). A key that adds an ordinal is one
    instance of a recurring category ("First response paper" of "Response
    Papers"), not the category."""
    if key in kinds:
        return [key]
    words = set(key.split())
    if not words:
        return []
    return [
        other
        for other, other_kind in kinds.items()
        if other_kind == kind
        and other
        and (
            words <= set(other.split())
            or (
                set(other.split()) <= words
                and not (words - set(other.split())) & _ORDINALS
            )
        )
    ]


def _match(found: dict[str, DerivedAssessment], key: str, kind: Kind) -> str | None:
    """The breakdown entry a dated line refers to, when exactly one does."""
    near = related_keys({other: item.kind for other, item in found.items()}, key, kind)
    return near[0] if len(near) == 1 else None


def derive(passages: Sequence[Passage], term: Term) -> list[DerivedAssessment]:
    """Every assessment the syllabus states, breakdown order first."""
    lines = _lines(passages)
    weighted = [
        (passage, line, parsed)
        for passage, line in lines
        if (parsed := _weighted(line)) is not None
    ]
    found: dict[str, DerivedAssessment] = {}
    # One "Extra credit 5%" line is not a grade breakdown.
    if len(weighted) >= 2:
        for passage, line, (title, weight, rest) in weighted:
            key = key_of(title)
            if not key or key in found:
                continue
            noted = _DATE_ONLY.search(rest)
            found[key] = DerivedAssessment(
                key=key,
                title=title,
                kind=kind_of(title),
                due_date=_date(noted, term) if noted else None,
                due_time=_time(rest),
                weight=weight,
                evidence=(Evidence(passage.source_id, passage.label, line),),
            )
    for passage, line in lines:
        dated = _dated(line, term)
        if dated is None:
            continue
        title, when, at = dated
        key = key_of(title)
        evidence = Evidence(passage.source_id, passage.label, line)
        matched = _match(found, key, kind_of(title))
        if matched is None:
            found[key] = DerivedAssessment(
                key=key,
                title=title,
                kind=kind_of(title),
                due_date=when,
                due_time=at,
                evidence=(evidence,),
            )
            continue
        item = found[matched]
        # The outline's own dated line is more specific than a note in the
        # breakdown, so its date and time win.
        found[matched] = replace(
            item,
            due_date=when,
            due_time=at or (item.due_time if item.due_date == when else None),
            evidence=item.evidence + (() if evidence in item.evidence else (evidence,)),
        )
    return list(found.values())
