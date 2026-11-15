"""Round-6 retest regressions: retrieval misses, grading, drafts, routing.

The cases are the ones docs/Stacks-round6-full.md reproduced without a model.
"""

from __future__ import annotations

from src.backend.artifacts.content import renumber
from src.backend.common.provider import _REFUSAL_RE
from src.backend.ingest.orchestrator import IngestionHandlers
from src.backend.retrieval import funnel, route
from src.backend.retrieval.config import load_retrieval_policy
from src.backend.retrieval.funnel import LABEL
from src.backend.retrieval.rerank import select_for_generation
from src.backend.student_model.grading import point_covered
from src.backend.tutor.chat import wants_overview
from src.backend.tutor.compose import _shuffle_quiz_options
from src.backend.tutor.critique import _names_fallacy
from src.backend.tutor.materials import _reflowed
from src.backend.tutor.work import _sheet_table, document_context
from tests.factories import insert_chunk, insert_source, make_course
from tests.test_rerank import _candidate, _score_policy
from tests.test_round5_regressions import _quiz


def test_br_between_table_rows_splits_the_row() -> None:
    paragraphs = _reflowed(["| A | B |<br>|---|---|<br>| 1 | 2 |"])
    assert paragraphs == ["| A | B |\n|---|---|\n| 1 | 2 |"]


def test_br_inside_a_cell_stays_inside_the_cell() -> None:
    paragraphs = _reflowed(
        [
            "| Date | Event |",
            "|---|---|",
            "| 1846 | War begins<br>Thornton Affair |",
        ]
    )
    assert "<br>" in paragraphs[0]
    assert paragraphs[0].count("\n") == 2


def test_plain_glued_bullets_split() -> None:
    paragraphs = _reflowed(["Intro: - item one - item two"])
    assert paragraphs[0].splitlines() == ["Intro:", "- item one", "- item two"]
    cited = _reflowed(["See the note [3].- plain bullet"])
    assert cited[0].splitlines()[-1] == "- plain bullet"


def test_a_hyphenated_compound_is_not_a_bullet() -> None:
    paragraphs = _reflowed(["The well - known treaty still stands."])
    assert paragraphs == ["The well - known treaty still stands."]


def test_role_reversed_passives_are_wrong_and_until_still_affirms() -> None:
    point = "Santa Anna defeated the Texans at the Alamo"
    assert not point_covered(
        "Santa Anna was defeated by the Texans at the Alamo", point
    )
    assert not point_covered(
        "Santa Anna is defeated, the Texans won at the Alamo", point
    )
    assert point_covered("The Texans were defeated by Santa Anna at the Alamo", point)
    money = "The United States paid Mexico $15 million"
    assert not point_covered("The United States was paid $15 million by Mexico", money)
    assert point_covered(
        "The United States did not pay Mexico $15 million until 1848", money
    )
    assert not point_covered(
        "Texas was not annexed, unless you count 1845",
        "Texas was annexed in 1845",
    )


def test_a_history_sentence_about_a_rejected_request_is_not_a_refusal() -> None:
    assert _REFUSAL_RE.match("Request rejected.")
    assert _REFUSAL_RE.match(
        "Your request was rejected as it may contain sensitive content."
    )
    assert not _REFUSAL_RE.match(
        "The request was rejected because Congress feared war with Mexico."
    )
    assert not _REFUSAL_RE.match(
        "The message was blocked due to the Union naval blockade."
    )
    assert not _REFUSAL_RE.match("Request refused as unconstitutional.")


def test_a_long_ocr_page_list_is_parsed_back_in_full() -> None:
    indexes = list(range(25))
    label = IngestionHandlers._page_labels(indexes)
    assert "(+" not in label
    failure = f"pages {label} could not be read after 2 attempts"
    assert IngestionHandlers._failed_indexes([failure]) == set(indexes)


def test_fallacy_labels_ignore_stop_words() -> None:
    assert not _names_fallacy(
        "The data points to a different reading.", "appeal_to_authority"
    )
    assert _names_fallacy("This is an appeal to authority.", "appeal_to_authority")


def test_an_ordinal_explanation_names_the_option_text() -> None:
    options = ["Alpha", "Beta", "Gamma", "Delta"]
    question = _shuffle_quiz_options(
        _quiz(options, 0, "This matches the first option.")
    )["questions"][0]
    assert "Alpha" in question["explanation"]
    assert "first option" not in question["explanation"].casefold()


def test_week_lists_parse_and_a_duration_does_not() -> None:
    assert route.parse_addresses("Make a quiz on Weeks 1, 2 and 3").weeks == (
        1,
        2,
        3,
    )
    assert route.parse_addresses("weeks 1 & 2").weeks == (1, 2)
    assert route.parse_addresses("week 3 and 4").weeks == (3, 4)
    assert route.parse_addresses("I studied 2 weeks 3 hours a day").weeks == ()
    assert route.parse_addresses("weeks 1-5 study guide").weeks == (1, 2, 3, 4, 5)


def test_a_label_pin_ignores_the_week_filter() -> None:
    course = make_course("Pin Across Weeks")
    week1 = insert_source(course.course_id, filename="Week1 notes.pdf")
    week3 = insert_source(course.course_id, filename="Week3 notes.pdf")
    table = insert_chunk(
        week1,
        "TABLE 2.2 Race of Major Hispanic Ancestries in the assigned readings "
        "for the first week of the course",
        chunk_index=0,
        label="page 14",
    )
    insert_chunk(
        week3,
        "The Week 3 reading discusses the rebellion and the assigned chapter "
        "in detail for the third week",
        chunk_index=0,
        label="page 1",
    )
    with __import__(
        "src.backend.common.db", fromlist=["connection"]
    ).connection() as conn:
        result = funnel.retrieve(
            conn,
            course.course_id,
            "Compare Table 2.2 with the Week 3 reading",
            load_retrieval_policy(),
        )
    assert result.route["week_filter"] == "matched"
    pinned = [candidate for candidate in result.candidates if LABEL in candidate.layers]
    assert [candidate.chunk_id for candidate in pinned] == [table]
    assert pinned[0].source_id == week1


def test_a_week_span_request_spreads_across_those_sources() -> None:
    question = "Create a study guide for the first exam covering Weeks 1-5"
    assert wants_overview(question, None) is True
    assert wants_overview("Make a study guide on Weber for Week 2", None) is False
    course = make_course("Week Span")
    week1 = insert_source(course.course_id, filename="Week1.pdf")
    week2 = insert_source(course.course_id, filename="Week2.pdf")
    week6 = insert_source(course.course_id, filename="Week6.pdf")
    for source, name in ((week1, "one"), (week2, "two"), (week6, "six")):
        for index in range(4):
            insert_chunk(
                source,
                f"Week {name} passage {index} covers the assigned readings "
                "and the lecture material for that week of the course",
                chunk_index=index,
                label=f"page {index + 1}",
            )
    from src.backend.common.db import connection

    with connection() as conn:
        result = funnel.overview(conn, course.course_id, 4, query=question)
    found = {candidate.source_id for candidate in result.candidates}
    assert found == {week1, week2}
    assert result.route["week_filter"] == "matched"


def test_score_mode_caps_kept_passages_at_generation_k(
    monkeypatch,
) -> None:
    from src.backend.common import provider

    monkeypatch.setattr(provider, "rerank_scores", lambda *_args: [5.0, 4.0, 3.0, 2.0])
    candidates = tuple(
        _candidate(f"passage {index} about the exam", index) for index in range(4)
    )
    chosen = select_for_generation(
        "exam",
        candidates,
        _score_policy(min_score=0.0, max_drop=1000.0, generation_k=2),
    )
    assert len(chosen) == 2


def test_source_word_citations_follow_renumbering() -> None:
    rewritten = renumber(
        {
            "explanation": "Source 23 states the figure, and source 2 does not.",
            "sources": [23],
        },
        {23: 1},
    )
    assert rewritten["explanation"] == (
        "Source 1 states the figure, and source 2 does not."
    )
    assert rewritten["sources"] == [1]


def test_a_spreadsheet_dump_renders_as_a_table() -> None:
    table = _sheet_table("A4=Weak FEMALE; B4=3; C4=0; row 5: A5=Total; B5=87; C5=87")
    assert table.splitlines()[0] == "| A | B | C |"
    assert "| Total | 87 | 87 |" in table.splitlines()
    assert "A5=" not in table


def test_document_sections_end_on_a_sentence() -> None:
    from src.backend.common.companion_config import load_companion_policy

    sentence = "The introduction explains the treaty of Guadalupe Hidalgo. "
    # Longer than the document window, so coverage is partial and each
    # included section has to stop on a sentence rather than mid-word.
    repeats = load_companion_policy().document_context_chars // len(sentence) + 40
    context, coverage = document_context(sentence * repeats, "introduction treaty")
    assert not coverage.complete
    assert "do not describe the document as cut off" in context
    for block in context.split("[D")[1:]:
        body = block.split("]", 1)[1].strip()
        assert body.endswith(".") or body.endswith("cut off.")


def test_ocr_rendering_encodes_png_outside_the_pdfium_lock(monkeypatch) -> None:
    """R6-NEW-m: the lock covers pdfium calls only. PNG encoding is most of
    the per-page time, and holding the lock for it made a page preview wait
    for a whole OCR batch."""
    import io

    from pypdf import PdfWriter
    from src.backend.ingest import extract

    encoded_while: list[bool] = []
    original = extract.png_bytes

    def tracking(image):
        encoded_while.append(extract.PDFIUM_LOCK.locked())
        return original(image)

    monkeypatch.setattr(extract, "png_bytes", tracking)
    writer = PdfWriter()
    for _ in range(3):
        writer.add_blank_page(width=300, height=400)
    buffer = io.BytesIO()
    writer.write(buffer)
    pages = extract.rasterize_pdf_bytes(
        buffer.getvalue(), max_pages=2, scale=1.0, pages=[2, 0, 9]
    )
    assert [page.page_index for page in pages] == [2, 0]
    assert all(page.image.startswith(b"\x89PNG") for page in pages)
    assert encoded_while == [False, False]
    assert not extract.PDFIUM_LOCK.locked()


def test_only_a_stripped_label_capitalizes_the_feedback() -> None:
    from src.backend.tutor.critique import _without_label

    assert _without_label("unsupported_claim: the claim needs a source.") == (
        "The claim needs a source."
    )
    assert _without_label("[1] shows the opposite.") == "[1] shows the opposite."
    assert _without_label("iPad sales are not evidence.") == (
        "iPad sales are not evidence."
    )


def test_a_repeated_ocr_cause_is_named_once() -> None:
    """With no provider every 4-page batch failed the same way, and the
    source's message repeated the cause once per batch."""
    cause = "could not be read after 1 attempt(s): no model provider configured"
    failures = [
        f"pages 1, 2, 3, 4 {cause}",
        "page 9 exceeds the OCR image byte limit",
        f"pages 5, 6, 7, 8 {cause}",
        f"pages 10, 11 {cause}",
        "pages 12, 13 came back without readable page breaks",
    ]
    merged = IngestionHandlers._merged_failures(failures)
    assert merged == [
        f"pages 1, 2, 3, 4, 5, 6, 7, 8, 10, 11 {cause}",
        "page 9 exceeds the OCR image byte limit",
        "pages 12, 13 came back without readable page breaks",
    ]
    assert IngestionHandlers._failed_indexes(merged) == {0, 1, 2, 3, 4, 5, 6, 7, 9, 10}
