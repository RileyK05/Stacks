from dataclasses import replace
from uuid import uuid4

import numpy as np
import pytest
from src.backend.common import provider
from src.backend.common.db import connection
from src.backend.common.embeddings_config import load_embedding_policy
from src.backend.graph.view import course_graph
from src.backend.ingest.extract import ExtractedSource, LocatorSpan
from src.backend.rag import store
from src.backend.rag.config import load_policy
from src.backend.rag.segment import segment, windows
from src.backend.retrieval.funnel import keyword_seam
from tests.factories import insert_source, make_course

# Runs on both dialects: SQLite and the web edition's Postgres (phase 3).
pytestmark = pytest.mark.usefixtures("dialect")


def _extracted(text: str) -> ExtractedSource:
    return ExtractedSource(
        text, (LocatorSpan(uuid4(), "section", 0, len(text), "Notes"),)
    )


def _publish(text: str):
    course = make_course("Passages")
    source = insert_source(course.course_id)
    with connection() as conn:
        prepared = store.prepare(conn, source, _extracted(text), load_policy())
        store.publish(conn, prepared)
        conn.commit()
    return course, source, prepared


def test_proof_is_one_passage_with_bounded_windows() -> None:
    text = (
        "# Chapter 1\n\nTheorem. This sequence converges.\n\n"
        "Proof. Assume convergence.\n\n"
    )
    text += "\n\n".join(
        f"Step {i}: choose epsilon and the next bound." for i in range(90)
    )
    text += "\n\nTherefore it converges. QED\n\nA separate remark."
    result = segment(text, load_policy(), token_count=len)
    proof = [span for span in result.passages if span.kind == "proof"]
    assert len(proof) == 1
    value = text[proof[0].start : proof[0].end]
    assert value.startswith("Theorem.") and "Step 89" in value and "QED" in value
    assert "separate remark" not in value
    bounded = windows(value, 128, 16, token_count=len)
    assert len(bounded) > 1
    assert all(len(value[a:b]) <= 128 for a, b in bounded)
    covered = set().union(*(set(range(a, b)) for a, b in bounded))
    assert covered == set(range(len(value)))
    assert "".join(text[p.start : p.end] for p in result.passages) == text


def test_chunking_only_counts_nearby_text_on_a_very_long_line() -> None:
    text = "x" * (128 * 800)
    policy = load_policy().model_copy(update={"target_tokens": 128})

    def count(value: str) -> int:
        assert len(value) <= 256
        return len(value)

    result = segment(text, policy, token_count=count)
    assert "".join(text[p.start : p.end] for p in result.passages) == text
    assert all(p.end - p.start <= 128 for p in result.passages)
    spans = windows(text, 128, 16, token_count=count)
    assert spans[0] == (0, 128) and spans[-1][1] == len(text)
    assert all(
        previous[1] - current[0] == 16
        for previous, current in zip(spans, spans[1:], strict=False)
    )


def test_semantic_change_splits_short_unrelated_paragraphs() -> None:
    text = "Limits describe nearby behavior.\n\nA grape boycott is collective activism."

    def encode(values):
        return [[1, 0] if "Limits" in value else [0, 1] for value in values]

    result = segment(text, load_policy(), encode=encode, token_count=len)
    assert len(result.passages) == 2 and result.semantic_used
    assert result.passages[1].boundary == "semantic"


def test_screen_merges_an_obvious_continuation_without_the_full_model() -> None:
    text = "Limits describe nearby behavior.\n\nA grape boycott is collective activism."

    def screen(values):
        return [[1.0, 0.0] for _ in values]

    def encode(values):
        pytest.fail("a screened boundary must not reach the full encoder")

    policy = load_policy().model_copy(update={"boundary_screen_similarity": 0.37})
    result = segment(text, policy, encode=encode, screen=screen, token_count=len)
    assert len(result.passages) == 1 and result.semantic_used


def test_screen_below_its_threshold_still_asks_the_full_model() -> None:
    text = "Limits describe nearby behavior.\n\nA grape boycott is collective activism."

    def screen(values):
        return [[1.0, 0.0] if "Limits" in value else [0.0, 1.0] for value in values]

    def encode(values):
        return [[1.0, 0.0] if "Limits" in value else [0.0, 1.0] for value in values]

    result = segment(text, load_policy(), encode=encode, screen=screen, token_count=len)
    assert len(result.passages) == 2
    assert result.passages[1].boundary == "semantic"


def test_screen_failure_falls_back_to_the_full_model() -> None:
    text = "Limits describe nearby behavior.\n\nA grape boycott is collective activism."

    def screen(values):
        raise RuntimeError("screen unavailable")

    def encode(values):
        return [[1.0, 0.0] if "Limits" in value else [0.0, 1.0] for value in values]

    result = segment(text, load_policy(), encode=encode, screen=screen, token_count=len)
    assert len(result.passages) == 2
    assert result.warning is None and result.semantic_used


def test_boundary_failure_preserves_all_source_text() -> None:
    text = "An introduction.\n\nThis assumes independence.\n\nThen apply the argument."

    def broken(values):
        raise RuntimeError("encoder unavailable")

    result = segment(text, load_policy(), encode=broken, token_count=len)
    assert not result.semantic_used and result.warning
    assert "".join(text[p.start : p.end] for p in result.passages) == text


def _paragraph(topic: str) -> str:
    return f"{topic} shapes how the population responds over many seasons. " * 2


def test_a_boundary_too_large_to_merge_is_never_encoded() -> None:
    text = f"{_paragraph('Predation') * 2}\n\n{_paragraph('Succession') * 2}"
    policy = load_policy().model_copy(update={"target_tokens": 400})

    def encode(values):
        pytest.fail("two paragraphs over the token target cannot merge")

    result = segment(text, policy, encode=encode, token_count=len)
    assert [p.boundary for p in result.passages] == ["structure", "structure"]
    assert not result.semantic_used


def test_only_boundaries_the_merge_can_use_are_encoded() -> None:
    first, second, third = (
        _paragraph(topic) for topic in ("Predation", "Competition", "Mutualism")
    )
    text = f"{first}\n\n{second}\n\n{third}"
    policy = load_policy().model_copy(update={"target_tokens": 300})
    asked: list[str] = []

    def encode(values):
        asked.extend(values)
        return [[1.0, 0.0] for _ in values]

    result = segment(text, policy, encode=encode, token_count=len)
    # The first two merge; the grown passage cannot take the third, so the
    # third paragraph's vector is never needed.
    assert len(result.passages) == 2 and result.semantic_used
    assert not any("Mutualism" in value for value in asked)


def test_an_encoder_failure_decides_every_boundary_by_structure() -> None:
    text = "\n\n".join(
        _paragraph(topic)
        for topic in ("Predation", "Competition", "Mutualism", "Succession")
    )
    policy = load_policy().model_copy(update={"target_tokens": 300})
    calls = 0

    def flaky(values):
        nonlocal calls
        calls += 1
        if calls > 1:
            raise RuntimeError("encoder unavailable")
        return [[1.0, 0.0], [0.0, 1.0]][: len(values)]

    result = segment(text, policy, encode=flaky, token_count=len)
    plain = segment(text, policy, token_count=len)
    assert result.warning and not result.semantic_used
    assert result.passages == plain.passages


def test_a_long_document_sends_each_block_to_the_encoder_once(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # 600 paragraphs too large to join in pairs: more than the 512-vector
    # window cache, which an up-front boundary pass used to overflow and
    # then encode every block a second time as its window.
    paragraphs = [
        f"Plot {i}: " + "grazing pressure limits regrowth in the meadow. " * 6
        for i in range(600)
    ]
    sent: list[str] = []
    embed = provider.embed_chunks

    def counted(texts):
        sent.extend(texts)
        return embed(texts)

    monkeypatch.setattr(provider, "embed_chunks", counted)
    _, _, prepared = _publish("\n\n".join(paragraphs))
    assert len(prepared.passages) == 600
    assert len(sent) == len(set(sent)) == 600


def test_page_breaks_do_not_request_semantic_vectors() -> None:
    first = "The first page is a complete paragraph.\n\n"
    second = "The next page is also a complete paragraph."

    def encode(values):
        pytest.fail("a fixed page break does not need semantic comparison")

    result = segment(
        first + second,
        load_policy(),
        encode=encode,
        token_count=len,
        page_breaks=(len(first),),
    )
    assert [(p.start, p.end, p.boundary) for p in result.passages] == [
        (0, len(first), "structure"),
        (len(first), len(first + second), "structure"),
    ]


def test_five_chapters_have_real_parent_nodes_and_no_prerequisite_edges() -> None:
    text = "\n\n".join(
        f"# Chapter {i}\n\nContent for chapter {i}." for i in range(1, 6)
    )
    course, _, prepared = _publish(text)
    graph = course_graph(course.course_id)
    chapters = {node.id for node in graph.nodes if node.kind == "container"}
    assert len(chapters) == 5
    assert all(p["container_id"] in chapters for p in prepared.passages)
    assert {edge.kind for edge in graph.edges} == {"contains"}


def test_retry_keeps_passage_identities() -> None:
    text = "# Chapter 1\n\nThe derivative measures change."
    _, source, before = _publish(text)
    with connection() as conn:
        after = store.prepare(conn, source, _extracted(text), load_policy())
        store.publish(conn, after)
        conn.commit()
    assert [p["chunk_id"] for p in before.passages] == [
        p["chunk_id"] for p in after.passages
    ]


def test_unchanged_text_does_not_let_an_older_preparation_overwrite_publication():
    text = "Limits describe nearby behavior."
    _, source, _ = _publish(text)
    with connection() as conn:
        first = store.prepare(conn, source, _extracted(text), load_policy())
        stale = store.prepare(conn, source, _extracted(text), load_policy())
        assert first.revision != stale.revision
        store.publish(conn, first)
        conn.commit()
        with pytest.raises(ValueError, match="source changed"):
            store.publish(conn, stale)
        conn.rollback()
        active = conn.execute(
            "SELECT revision FROM source_indexes WHERE source_id = ?", (source,)
        ).fetchone()
        assert active["revision"] == first.revision


def test_failed_encoding_keeps_the_previous_index(monkeypatch) -> None:
    course, source, before = _publish("Derivatives measure change.")
    monkeypatch.setattr(provider, "embed_chunks", lambda texts: [[float("nan")]])
    with connection() as conn:
        with pytest.raises(ValueError, match="invalid search-window"):
            store.prepare(conn, source, _extracted("A replacement."), load_policy())
        hits = keyword_seam(conn, course.course_id, "derivatives", 10)
    assert set(hits) == {p["chunk_id"] for p in before.passages}


def test_whitespace_only_passages_are_not_stored_or_embedded(monkeypatch) -> None:
    embedded = []

    def capture(texts):
        embedded.extend(texts)
        return np.ones(
            (len(texts), load_embedding_policy().dimension), dtype=np.float32
        )

    monkeypatch.setattr(provider, "embed_chunks", capture)
    text = "Opening definition.\n\n" + ("\n" * 12)
    _, _, prepared = _publish(text)
    assert prepared.passages
    assert all(row["text"].strip() for row in prepared.passages)
    assert embedded and all(value.strip() for value in embedded)


def test_indexing_reuses_identical_boundary_and_search_embeddings(monkeypatch) -> None:
    embedded = []

    def capture(texts):
        embedded.extend(texts)
        dimension = load_embedding_policy().dimension
        return [
            [1.0, 0.0] + [0.0] * (dimension - 2)
            if "Limits" in text
            else [0.0, 1.0] + [0.0] * (dimension - 2)
            for text in texts
        ]

    monkeypatch.setattr(provider, "embed_chunks", capture)
    _, _, prepared = _publish(
        "Limits describe nearby behavior.\n\nA grape boycott is collective activism."
    )
    assert len(prepared.passages) == len(prepared.search_windows) == 2
    assert len(embedded) == len(set(embedded)) == 2


def test_reindex_reuses_window_bytes_only_under_matching_fingerprint(
    monkeypatch,
) -> None:
    text = "Derivatives measure change."
    _, source, first = _publish(text)
    requested = []
    embed = provider.embed_chunks

    def capture(texts):
        requested.extend(texts)
        return embed(texts)

    monkeypatch.setattr(provider, "embed_chunks", capture)
    with connection() as conn:
        second = store.prepare(conn, source, _extracted(text), load_policy())
        assert second.search_windows == first.search_windows
        assert not requested

        conn.execute("UPDATE source_indexes SET embedding_fingerprint = NULL")
        conn.commit()
        store.prepare(conn, source, _extracted(text), load_policy())
        assert requested == [text]


def test_failed_publication_rolls_back_every_index_row() -> None:
    course, source, before = _publish("Derivatives measure change.")
    with connection() as conn:
        prepared = store.prepare(
            conn, source, _extracted("A replacement."), load_policy()
        )
        bad_windows = tuple(
            {**row, "embedding": b"bad"} for row in prepared.search_windows
        )
        with pytest.raises(Exception, match="(?i)check constraint"):
            store.publish(conn, replace(prepared, search_windows=bad_windows))
        conn.rollback()
        hits = keyword_seam(conn, course.course_id, "derivatives", 10)
        index = conn.execute(
            "SELECT revision FROM source_indexes WHERE source_id = ?", (source,)
        ).fetchone()
    assert set(hits) == {p["chunk_id"] for p in before.passages}
    assert index["revision"] == before.revision


def test_deleted_course_cannot_publish_a_prepared_index() -> None:
    course, source, _ = _publish("Limits describe nearby behavior.")
    with connection() as conn:
        prepared = store.prepare(
            conn, source, _extracted("A replacement."), load_policy()
        )
        conn.execute(
            "UPDATE courses SET deleted_at = now_utc(), purge_after = now_utc()"
            " WHERE course_id = ?",
            (course.course_id,),
        )
        conn.commit()
        with pytest.raises(ValueError, match="source changed"):
            store.publish(conn, prepared)
        conn.rollback()


def test_window_embeddings_are_normalized_and_graph_selection_is_scoped() -> None:
    course, source, prepared = _publish("Limits describe nearby behavior.")
    assert course_graph(course.course_id, []).nodes == []
    assert course_graph(course.course_id, [source]).nodes
    for row in prepared.search_windows:
        vector = np.frombuffer(row["embedding"], dtype="<f4")
        assert np.linalg.norm(vector) == pytest.approx(1.0)
