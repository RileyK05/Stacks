"""Explicit-address routing (plan-score-retrieval.md Phase 1): labels, weeks,
source-week inference, the funnel filters, follow-up scoping and rerank pins.
"""

from __future__ import annotations

from dataclasses import replace
from uuid import UUID, uuid4

import pytest
from src.backend.common import provider
from src.backend.common.db import connection
from src.backend.retrieval import funnel, route
from src.backend.retrieval.config import (
    RoutePolicy,
    load_rerank_policy,
    load_retrieval_policy,
)
from src.backend.retrieval.funnel import LABEL, Candidate
from src.backend.retrieval.rerank import select_for_generation
from src.backend.tutor.chat import ChatContext, retrieval_query
from tests.factories import insert_chunk, insert_source, make_course

POLICY = RoutePolicy(
    enabled=True,
    label_kinds=("table", "figure", "fig", "equation", "eq", "chapter"),
    label_limit=5,
)


@pytest.mark.parametrize(
    ("text", "labels", "weeks"),
    [
        ("Reproduce Table 2.2", ("table 2.2",), ()),
        ("Show me Fig. 3 please", ("figure 3",), ()),
        ("What does Table 2.2a report?", ("table 2.2a",), ()),
        ("Make a quiz on Week 3", (), (3,)),
        ("weeks 1-5 study guide", (), (1, 2, 3, 4, 5)),
        ("weeks 1 to 5", (), (1, 2, 3, 4, 5)),
        ("weeks 1\u20135", (), (1, 2, 3, 4, 5)),
        ("week 99 is out of range", (), ()),
        ("hello world", (), ()),
    ],
)
def test_parse_addresses(
    text: str, labels: tuple[str, ...], weeks: tuple[int, ...]
) -> None:
    addresses = route.parse_addresses(text, POLICY)
    assert addresses.labels == labels
    assert addresses.weeks == weeks
    assert addresses.empty() == (not labels and not weeks)


def test_label_phrase_keeps_single_characters() -> None:
    assert route.label_phrase("table 2.2") == '"table 2 2"'
    assert route.label_phrase("figure 3a") == '"figure 3a"'


def test_label_phrase_does_not_match_a_longer_number() -> None:
    course = make_course("Route Course")
    source = insert_source(course.course_id, filename="Week1 notes.pdf")
    exact = insert_chunk(
        source,
        "TABLE 2.2 Race of Major Hispanic Ancestries",
        chunk_index=0,
        label="page 14",
    )
    longer = insert_chunk(
        source, "Table 2.20 Other Ancestry Data", chunk_index=1, label="page 15"
    )
    with connection() as conn:
        found = funnel.label_seam(conn, course.course_id, "table 2.2", 10)
    assert exact in found
    assert longer not in found
    assert found[exact].layers == frozenset({LABEL})


def test_source_weeks_infers_from_filenames() -> None:
    course = make_course("Week Course")
    week1 = insert_source(course.course_id, filename="Week1.pdf")
    week10 = insert_source(course.course_id, filename="Week 10 notes")
    wk03 = insert_source(course.course_id, filename="wk_03 slides")
    weeks4 = insert_source(course.course_id, filename="Weeks 4 notes.pdf")
    none = insert_source(course.course_id, filename="syllabus.pdf")
    weekend = insert_source(course.course_id, filename="weekend notes.pdf")
    with connection() as conn:
        weeks = route.source_weeks(conn, course.course_id)
    assert weeks == {
        week1: (1,),
        week10: (10,),
        wk03: (3,),
        weeks4: (4,),
        none: (),
        weekend: (),
    }


def _week_course() -> tuple[object, UUID, UUID]:
    course = make_course("Week Filter Course")
    week1 = insert_source(course.course_id, filename="Week1 notes.pdf")
    week3 = insert_source(course.course_id, filename="Week3 notes.pdf")
    insert_chunk(
        week1,
        "quiz week one covers the assigned readings and the lecture material "
        "for the first week of the course",
        label="page 1",
    )
    insert_chunk(
        week3,
        "quiz week three covers the assigned readings and the lecture material "
        "for the third week of the course",
        label="page 1",
    )
    return course, week1, week3


def test_week_address_filters_to_that_source() -> None:
    course, _week1, week3 = _week_course()
    with connection() as conn:
        result = funnel.retrieve(
            conn, course.course_id, "Make a quiz on Week 3", load_retrieval_policy()
        )
    assert result.route["week_filter"] == "matched"
    assert result.candidates
    assert {candidate.source_id for candidate in result.candidates} == {week3}


def test_a_week_with_no_source_fails_open() -> None:
    course, week1, week3 = _week_course()
    with connection() as conn:
        result = funnel.retrieve(
            conn, course.course_id, "Make a quiz on Week 9", load_retrieval_policy()
        )
    assert result.route["week_filter"] == "no_match"
    found = {candidate.source_id for candidate in result.candidates}
    assert found & {week1, week3}


def test_a_label_is_pinned_ahead_of_generic_table_matches() -> None:
    course = make_course("Table Pin Course")
    source = insert_source(course.course_id, filename="Week1 notes.pdf")
    for index in range(10):
        insert_chunk(
            source,
            f"table of contents entry {index} lists the assigned readings "
            "and the lecture topics for this part of the course",
            chunk_index=index,
            label=f"page {index + 1}",
        )
    table = insert_chunk(
        source,
        "TABLE 2.2 Race of Major Hispanic Ancestries in the assigned readings "
        "for the first week of the course",
        chunk_index=10,
        label="page 20",
    )
    with connection() as conn:
        result = funnel.retrieve(
            conn, course.course_id, "Reproduce Table 2.2", load_retrieval_policy()
        )
    assert result.route["labels"] == ["table 2.2"]
    assert result.candidates[0].chunk_id == table
    assert LABEL in result.candidates[0].layers


# --- follow-up scoping (R5-NEW-p) -----------------------------------------


def test_a_follow_up_naming_an_address_drops_previous_questions() -> None:
    context = ChatContext(
        summary="",
        recent=(),
        previous_questions=("what does Resendez argue", "and the encomienda"),
    )
    addressed = retrieval_query("Reproduce Table 2.2", context)
    assert "Resendez" not in addressed
    assert "Table 2.2" in addressed
    unaddressed = retrieval_query("what about that", context)
    assert "and the encomienda" in unaddressed


# --- rerank pins ----------------------------------------------------------


def _candidate(text: str, index: int) -> Candidate:
    return Candidate(
        chunk_id=uuid4(),
        source_id=uuid4(),
        locator_id=uuid4(),
        chunk_index=index,
        text=text,
        layers=frozenset({"keyword"}),
        rank=1.0,
    )


def test_a_pinned_candidate_survives_the_reranker(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    pin = replace(
        _candidate("TABLE 2.2 Race of Major Hispanic Ancestries", 0),
        layers=frozenset({LABEL}),
    )
    others = tuple(
        _candidate(text, index + 1)
        for index, text in enumerate(
            ("office hours", "the exam is worth forty percent")
        )
    )

    def scores(model: str, question: str, texts: list[str]) -> list[float]:
        return [10.0 for _ in texts]

    monkeypatch.setattr(provider, "rerank_scores", scores)
    policy = load_rerank_policy().model_copy(update={"generation_k": 1})
    chosen = select_for_generation("reproduce table 2.2", (pin, *others), policy)
    assert chosen[0].chunk_id == pin.chunk_id


# --- source kinds ("the Week 4 readings") ------------------------------------

READINGS = frozenset({"textbook", "notes"})


@pytest.mark.parametrize(
    ("question", "expected"),
    [
        ("Summarize the Week 4 readings", READINGS),
        ("Explain the article on the census", READINGS),
        ("According to the Ortiz reading, not the lecture, how many?", READINGS),
        ("What did the lecture slides say about Week 3?", frozenset({"slides"})),
        ("Reading the slides, what is the main claim?", frozenset({"slides"})),
        # Both kinds named: nothing to choose between.
        ("Compare the reading with the lecture", None),
        # "reading" as a verb is not a kind of source.
        ("I am reading about the treaty", None),
        ("What is the turnout gap?", None),
    ],
)
def test_a_named_kind_of_source_becomes_source_types(
    question: str, expected: frozenset[str] | None
) -> None:
    assert route.source_types_named(question) == expected


def test_a_negated_kind_alone_excludes_it() -> None:
    types = route.source_types_named("Quiz me on everything except the slides")
    assert types is not None
    assert "slides" not in types and {"textbook", "notes", "syllabus"} <= types


def test_a_kind_alone_is_not_a_self_contained_address() -> None:
    assert route.parse_addresses("what about the readings?", POLICY).empty()


def _kind_course() -> tuple[object, UUID, UUID, UUID]:
    course = make_course("Kind Course")
    slides = insert_source(course.course_id, filename="Week4_Sep14.pdf")
    reading = insert_source(course.course_id, filename="Week4 Ortiz reading.pdf")
    other = insert_source(course.course_id, filename="Week3 Quintero reading.pdf")
    with connection() as conn:
        conn.execute(
            "UPDATE sources SET source_type = 'slides' WHERE source_id = ?", (slides,)
        )
        conn.commit()
    for source, text in (
        (slides, "week four lecture outline: movements, organizing and the readings"),
        (reading, "week four reading: movements grew from local organizing"),
        (other, "week three reading: movements and the war that came before"),
    ):
        insert_chunk(source, text, label="page 1")
    return course, slides, reading, other


def test_a_named_kind_narrows_within_the_named_week() -> None:
    course, _slides, reading, _other = _kind_course()
    with connection() as conn:
        result = funnel.retrieve(
            conn,
            course.course_id,
            "Summarize the Week 4 readings on movements",
            load_retrieval_policy(),
        )
    assert result.route["week_filter"] == "matched"
    assert result.route["kind_filter"] == "matched"
    assert {candidate.source_id for candidate in result.candidates} == {reading}


def test_a_kind_with_no_source_of_that_type_fails_open() -> None:
    course, slides, reading, _other = _kind_course()
    with connection() as conn:
        conn.execute(
            "UPDATE sources SET source_type = 'slides' WHERE source_id = ?", (reading,)
        )
        conn.commit()
        result = funnel.retrieve(
            conn,
            course.course_id,
            "Summarize the Week 4 readings on movements",
            load_retrieval_policy(),
        )
    assert result.route["kind_filter"] == "no_match"
    assert {candidate.source_id for candidate in result.candidates} == {
        slides,
        reading,
    }


def test_a_quiz_on_a_weeks_readings_is_a_spread_of_those_readings() -> None:
    from src.backend.tutor.chat import wants_overview

    question = "Make a 10-question quiz on the Week 4 readings"
    assert wants_overview(question, None)
    course, _slides, reading, _other = _kind_course()
    with connection() as conn:
        result = funnel.overview(conn, course.course_id, 6, query=question)
    assert result.route["kind_filter"] == "matched"
    assert {candidate.source_id for candidate in result.candidates} == {reading}


# --- named authors ("the Ortiz reading") ----------------------------------


@pytest.mark.parametrize(
    ("text", "names"),
    [
        ("Make flashcards about the Ortiz reading", ("ortiz",)),
        ("explain the main idea from ortiz", ("ortiz",)),
        ("What does Ortiz mean by the long road?", ("ortiz",)),
        ("Summarize Quintero's argument", ("quintero",)),
        ("Study guide on the Ortiz and Quintero readings", ("ortiz", "quintero")),
        ("Rivas et al. argue that change was slow", ("rivas",)),
        ("quiz me on the Valle-Jiménez chapter", ("vallejimenez",)),
        # Not author mentions: a topic, a verb, a comparison beyond the names.
        ("Which organization modeled itself on Black Power?", ()),
        ("I am reading about the treaty", ()),
        ("Compare the Ortiz reading with the lecture", ()),
        ("How does Ortiz compare with the other readings?", ()),
        ("Summarize the Week 4 readings", ()),
    ],
)
def test_names_mentioned_as_authors(text: str, names: tuple[str, ...]) -> None:
    assert route.names_mentioned(text) == names


def _author_course() -> tuple[object, dict[str, UUID]]:
    course = make_course("Author Course")
    files = {
        "ortiz": "Ortiz_2022_Ch1.pdf",
        "morales": "Morales_2014.pdf",
        "delavega": "DeLucaDeLaVega_2015_p75-96.pdf",
        "slides": "Ortiz_lecture_Week2.pdf",
        "week2": "Week2 Quintero notes.pdf",
    }
    ids = {
        key: insert_source(course.course_id, filename=name)
        for key, name in files.items()
    }
    with connection() as conn:
        conn.execute(
            "UPDATE sources SET source_type = 'slides' WHERE source_id = ?",
            (ids["slides"],),
        )
        conn.commit()
    texts = {
        "ortiz": "The long road: movements grew from local organizing in the valley.",
        "morales": "Categories of identity were made by census forms and movements.",
        "delavega": "Policy shifted as movements pressed congress for change.",
        "slides": "Lecture outline on movements, organizing and the assigned readings.",
        "week2": "Notes on the origins of movements before the war years began.",
    }
    for key, source in ids.items():
        insert_chunk(source, texts[key], label="page 1")
    return course, ids


def test_a_named_author_resolves_to_a_whole_name_in_a_reading_filename() -> None:
    course, ids = _author_course()
    with connection() as conn:

        def named(*names: str) -> set[UUID]:
            found, _matched = route.name_sources(conn, course.course_id, names)
            return set(found or ())

        assert named("ortiz") == {ids["ortiz"]}, "slides name no author"
        assert named("mora") == set(), "Mora is not Morales"
        assert named("vega") == named("deluca") == {ids["delavega"]}
        # A filename that starts with a week names no author.
        assert named("quintero") == set()
        assert route.name_sources(conn, course.course_id, ("cesar", "ortiz")) == (
            (ids["ortiz"],),
            ("ortiz",),
        )


def test_a_named_author_narrows_the_search_and_an_unknown_one_fails_open() -> None:
    course, ids = _author_course()
    with connection() as conn:
        named = funnel.retrieve(
            conn,
            course.course_id,
            "What does Ortiz say about movements?",
            load_retrieval_policy(),
        )
        unknown = funnel.retrieve(
            conn,
            course.course_id,
            "What does Chavez say about movements?",
            load_retrieval_policy(),
        )
    assert named.route["author_filter"] == "matched"
    assert named.route["authors"] == ["ortiz"]
    assert {c.source_id for c in named.candidates} == {ids["ortiz"]}
    assert unknown.route["author_filter"] == "no_match"
    assert len({c.source_id for c in unknown.candidates}) > 1


def test_a_resolved_author_skips_the_relevance_gate(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Task wording ("make flashcards about...") scores low against the
    right reading's passages, like a week request does."""
    from src.backend.retrieval import rerank

    monkeypatch.setattr(
        provider, "rerank_scores", lambda _m, _q, texts: [-9.0] * len(texts)
    )
    candidate = Candidate(
        chunk_id=uuid4(),
        source_id=uuid4(),
        locator_id=uuid4(),
        chunk_index=0,
        text="a passage",
        layers=frozenset({"keyword"}),
        rank=1.0,
    )
    policy = load_rerank_policy().model_copy(update={"relevance_floor": -7.0})
    question = "Make flashcards about the Ortiz reading"
    with pytest.raises(rerank.NothingAboveFloorError):
        select_for_generation(question, (candidate,), policy, require_relevance=True)
    assert select_for_generation(
        question,
        (candidate,),
        policy,
        require_relevance=True,
        addressed=rerank.addressed_by_route({"author_filter": "matched"}),
    )
    assert not rerank.addressed_by_route({"author_filter": "no_match"})
