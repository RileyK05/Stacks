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

# Runs on both dialects: SQLite and the web edition's Postgres (phase 3).
pytestmark = pytest.mark.usefixtures("dialect")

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


def test_a_follow_up_naming_a_reading_drops_previous_questions() -> None:
    """After questions about Gutierrez, "quiz me on resendez" must search
    Resendez alone; the earlier questions pulled in Gutierrez passages and the
    quiz came back about the wrong reading."""
    reading = uuid4()
    names = {reading: frozenset({"resendez"}), uuid4(): frozenset({"gutierrez"})}
    context = ChatContext(
        summary="", recent=(), previous_questions=("whats the gutierrez one about",)
    )
    query = retrieval_query("quiz me on resendez", context, names)
    assert "gutierrez" not in query.casefold()
    assert "resendez" in query.casefold()
    assert "gutierrez" in retrieval_query("quiz me on that", context, names)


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
    policy = load_rerank_policy().model_copy(
        update={"mode": "top_k", "relevance_floor": -7.0}
    )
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


# --- source-name routing ------------------------------------------------------


def test_filename_names_split_authors_and_drop_generic_words() -> None:
    assert route.filename_names("GarciaSanchez_2021_Ch2.pdf") == {
        "garcia",
        "sanchez",
        "garciasanchez",
    }
    assert route.filename_names("Holloway_2021_Ch1-3_Searchable.pdf") == {"holloway"}
    assert route.filename_names("Week1_Aug26.pdf") == frozenset()


def test_named_sources_match_whole_words_without_accents() -> None:
    a, b = uuid4(), uuid4()
    names = {a: frozenset({"resendez"}), b: frozenset({"holloway"})}
    assert route.named_sources("What does Reséndez argue?", names) == {a}
    assert route.named_sources("Compare Resendez and Holloway", names) == {a, b}
    assert route.named_sources("What is a resendezvous?", names) == set()


def _named_course() -> tuple[object, UUID, UUID]:
    course = make_course("Named Source Course")
    syllabus = insert_source(course.course_id, filename="Syllabus.pdf")
    reading = insert_source(course.course_id, filename="Resendez_2016.pdf")
    insert_chunk(
        syllabus,
        "Week two readings: Resendez, The Other Slavery, pages one to twelve, "
        "assigned before the Monday lecture",
        label="page 1",
    )
    insert_chunk(
        reading,
        "The very word slavery brings to mind African bodies in the hold of a "
        "ship, yet Indians were enslaved across the West for centuries",
        label="page 1",
    )
    return course, syllabus, reading


def test_a_source_named_by_its_author_is_retrieved_even_without_the_name() -> None:
    """Book pages rarely print the author's name: before name routing, the
    question only matched the syllabus line that lists the reading."""
    course, _syllabus, reading = _named_course()
    with connection() as conn:
        result = funnel.retrieve(
            conn,
            course.course_id,
            "What is the main argument of the Resendez reading?",
            load_retrieval_policy(),
        )
    assert result.route["name_filter"] == "matched"
    assert {candidate.source_id for candidate in result.candidates} == {reading}


def test_no_named_source_leaves_the_search_open() -> None:
    course, syllabus, reading = _named_course()
    with connection() as conn:
        result = funnel.retrieve(
            conn,
            course.course_id,
            "Which readings cover slavery?",
            load_retrieval_policy(),
        )
    assert result.route["name_filter"] == "off"
    assert {c.source_id for c in result.candidates} & {syllabus, reading}


def test_a_week_filter_keeps_sources_that_name_no_week() -> None:
    """Readings are rarely named by week: "Weeks 1-3" must not narrow the
    search to the one slide deck whose filename says "Week1"."""
    course, week1, week3 = _week_course()
    reading = insert_source(course.course_id, filename="Gutierrez_1995.pdf")
    insert_chunk(
        reading,
        "quiz material on conquest and the treaty for the readings of the "
        "course, assigned before the first exam",
        label="page 1",
    )
    with connection() as conn:
        result = funnel.retrieve(
            conn, course.course_id, "Make a quiz on Week 3", load_retrieval_policy()
        )
    assert result.route["week_filter"] == "matched"
    found = {candidate.source_id for candidate in result.candidates}
    assert reading in found
    assert week1 not in found


def test_comparing_two_named_readings_keeps_both() -> None:
    """ "Compare Resendez with Gutierrez" was answered from Gutierrez alone
    ("the text does not contain any information about Resendez")."""
    course = make_course("Compare Course")
    resendez = insert_source(course.course_id, filename="Resendez_2016.pdf")
    gutierrez = insert_source(course.course_id, filename="Gutierrez_1995.pdf")
    insert_chunk(
        resendez,
        "Indian captives were taken across the Southwest for centuries by "
        "colonists and later by Native slavers themselves",
        label="page 1",
    )
    for index in range(12):
        insert_chunk(
            gutierrez,
            f"passive victims of conquest is a view the chapter rejects {index}, "
            "describing how Mexican Americans adapted and resisted",
            chunk_index=index,
            label=f"page {index + 1}",
        )
    with connection() as conn:
        result = funnel.retrieve(
            conn,
            course.course_id,
            "Compare Resendez with Gutierrez on passive victims",
            load_retrieval_policy(),
        )
    found = {candidate.source_id for candidate in result.candidates}
    assert found == {resendez, gutierrez}
    chosen = select_for_generation(
        "Compare Resendez with Gutierrez on passive victims",
        result.candidates,
        load_rerank_policy().model_copy(update={"generation_k": 2}),
    )
    assert {c.source_id for c in chosen} == {resendez, gutierrez}


def test_a_course_spread_of_a_few_readings_keeps_each_through_the_reranker(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A study guide for exam 1 left Holloway out: the reranker preferred the
    other readings' passages."""
    course = make_course("Spread Course")
    sources = [
        insert_source(course.course_id, filename=f"Reading{n}.pdf") for n in range(3)
    ]
    for source in sources:
        for index in range(4):
            insert_chunk(
                source,
                f"passage {index} of this reading about conquest and identity "
                "in the borderlands",
                chunk_index=index,
                label=f"page {index + 1}",
            )
    with connection() as conn:
        spread = funnel.overview(conn, course.course_id, 12)
    assert {c.source_id for c in spread.candidates[:3]} == set(sources), (
        "interleaved: a token budget that keeps the first passages keeps every reading"
    )

    def scores(model: str, question: str, texts: list[str]) -> list[float]:
        return [10.0 if i < 3 else 0.0 for i in range(len(texts))]

    monkeypatch.setattr(provider, "rerank_scores", scores)
    chosen = select_for_generation(
        "study guide", spread.candidates, load_rerank_policy()
    )
    assert {c.source_id for c in chosen} == set(sources)


def test_the_cached_vector_index_sees_new_material() -> None:
    """Vectors are kept in memory between questions; a passage indexed after
    the first question must still be found by the next one."""
    from tests.factories import add_chunk

    course = make_course("Vector Cache Course")
    first = add_chunk(
        course.course_id, "far away text", embedding=[0.0, 1.0], embedding_model="m"
    )
    with connection() as conn:
        found = funnel.embedding_seam(conn, course.course_id, [1.0, 0.0], "m", 5)
    assert list(found) == [first]
    second = add_chunk(
        course.course_id, "the closest text", embedding=[1.0, 0.0], embedding_model="m"
    )
    with connection() as conn:
        found = funnel.embedding_seam(conn, course.course_id, [1.0, 0.0], "m", 5)
    assert list(found)[0] == second
