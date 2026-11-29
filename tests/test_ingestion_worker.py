"""End-to-end ingestion worker tests.

Exercises the full loop: upload enqueues, the worker claims batches and
runs pipelines, run/source/queue states are consistent after either
terminal outcome, stale claims are released (the laptop-slept-mid-run
case), live claims are fenced by their heartbeat, and requeue produces a
new run.
"""

import asyncio
import io
from datetime import UTC, datetime, timedelta
from uuid import UUID, uuid4

import pytest
from src.backend.common import courses_repo, generation, providers, sources_repo
from src.backend.common.db import connection
from src.backend.common.provider import (
    GenerationResult,
    ModelOutputTruncatedError,
    ProviderRequestRejectedError,
    ProviderUnavailableError,
)
from src.backend.common.schemas.base import IngestionStage, IngestionStatus, SourceType
from src.backend.ingest import extract, orchestrator, runs, worker
from src.backend.ingest.extract import (
    ExtractedSource,
    RasterizedPage,
    _join_pages,
    _pdf_locators,
    assess_pages,
)
from src.backend.ingest.pipeline import StageWarning

# Runs on both dialects: SQLite and the web edition's Postgres (phase 3).
pytestmark = pytest.mark.usefixtures("dialect")

BODY = "\n\n".join(
    f"Paragraph {i}: the mitochondria is the powerhouse of the cell {i}." * 3
    for i in range(30)
)
LONG_AGO = datetime.now(UTC) - worker.STALE_CLAIM_AFTER - timedelta(minutes=5)


@pytest.fixture
def course_id() -> UUID:
    return courses_repo.create_course("Worker Course").course_id


def _upload(
    course_id: UUID,
    body: bytes = BODY.encode(),
    *,
    mime_type: str = "text/plain",
) -> sources_repo.StoredSource:
    return sources_repo.upload_source(
        course_id,
        filename="notes.txt",
        mime_type=mime_type,
        source_type=SourceType.NOTES,
        stream=io.BytesIO(body),
    )


def _queue_row(source_id: UUID) -> dict | None:
    with connection() as conn:
        return conn.execute(
            "SELECT reason, claimed_at, heartbeat_at FROM pending_ingestion"
            " WHERE source_id = ?",
            (source_id,),
        ).fetchone()


def _set_claim(source_id: UUID, claimed_at, heartbeat_at) -> None:
    with connection() as conn:
        conn.execute(
            "UPDATE pending_ingestion SET claimed_at = ?, heartbeat_at = ?"
            " WHERE source_id = ?",
            (claimed_at, heartbeat_at, source_id),
        )
        conn.commit()


def _release_and_claim() -> list[dict]:
    with connection() as conn:
        worker._release_stale_claims(conn)
        conn.commit()
    with connection() as conn:
        claimed = runs.claim_pending_sources(conn, limit=1)
        conn.commit()
    return claimed


def _source_status(source_id: UUID) -> str:
    with connection() as conn:
        return conn.execute(
            "SELECT status FROM sources WHERE source_id = ?", (source_id,)
        ).fetchone()["status"]


def test_upload_enqueues_for_ingestion(course_id: UUID) -> None:
    stored = _upload(course_id)
    assert _queue_row(stored.source_id)["reason"] == "uploaded_new_source"


def test_worker_indexes_text_sources_and_clears_the_queue(course_id: UUID) -> None:
    stored = _upload(course_id)
    attempted, succeeded = worker.process_batch(limit=10)
    assert (attempted, succeeded) == (1, 1)
    assert _source_status(stored.source_id) == "indexed"
    assert _queue_row(stored.source_id) is None
    with connection() as conn:
        assert (
            conn.execute("SELECT COUNT(*) AS n FROM chunk_embeddings").fetchone()["n"]
            >= 1
        )


def test_worker_continues_after_failure_and_coalesces_graph_refresh(
    course_id: UUID, monkeypatch: pytest.MonkeyPatch
) -> None:
    bad = _upload(course_id, b" \n\n ")
    good = [_upload(course_id, f"Document {i}\n\n{BODY}".encode()) for i in range(4)]
    refreshed = []

    def refresh(course: UUID) -> None:
        assert course == course_id
        refreshed.append(
            sum(_source_status(source.source_id) == "indexed" for source in good)
        )

    monkeypatch.setattr(worker, "refresh_course_graph", refresh)
    assert worker.process_batch(limit=3) == (3, 2)
    assert _source_status(bad.source_id) == "failed"
    assert worker.process_batch(limit=3) == (2, 2)
    assert refreshed == [2, 4]
    assert all(_queue_row(source.source_id) is None for source in [bad, *good])


def test_mixed_source_indexes_when_malformed_ocr_only_affects_blank_pages(
    course_id: UUID, monkeypatch
) -> None:
    pages = ["The course definition remains readable. " * 8 for _ in range(50)] + [
        "",
        "",
    ]
    report = assess_pages(pages, min_page_chars=20, quality_floor=0.35)
    extracted = ExtractedSource(
        _join_pages(pages), _pdf_locators(pages), tuple(pages), report
    )
    monkeypatch.setattr(extract, "extract", lambda *args, **kwargs: extracted)
    rendered_batches = []

    def render(*args, pages, **kwargs):
        rendered_batches.append(tuple(pages))
        return [RasterizedPage(index, b"png") for index in pages]

    monkeypatch.setattr(extract, "rasterize_pages_with_ids", render)
    monkeypatch.setattr(
        orchestrator.provider,
        "generate",
        lambda *args, **kwargs: GenerationResult(
            "one response for two pages without a boundary", "test", 1, 1
        ),
    )
    stored = _upload(course_id, b"fixture", mime_type="text/plain")
    attempted, succeeded = worker.process_batch(limit=10)
    assert (attempted, succeeded) == (1, 1)
    assert rendered_batches == [(50, 51)]
    assert _source_status(stored.source_id) == "indexed"
    with connection() as conn:
        coverage = conn.execute(
            "SELECT pages_total, pages_empty, pages_ocr FROM source_indexes"
            " WHERE source_id = ?",
            (stored.source_id,),
        ).fetchone()
        stage = conn.execute(
            "SELECT status, error_message FROM ingestion_stage_runs"
            " WHERE run_id = (SELECT run_id FROM ingestion_runs WHERE source_id = ?)"
            " AND stage = ?",
            (stored.source_id, IngestionStage.OCR.value),
        ).fetchone()
    assert (
        coverage["pages_total"],
        coverage["pages_empty"],
        coverage["pages_ocr"],
    ) == (52, 0, 2)
    assert stage["status"] == IngestionStatus.SUCCEEDED.value
    assert stage["error_message"] is None


def test_ocr_retry_reuses_successful_pages_until_index_is_complete(
    course_id: UUID, monkeypatch: pytest.MonkeyPatch
) -> None:
    pages = ["Original text with sufficient coverage.", "", ""]
    extracted = ExtractedSource(
        _join_pages(pages),
        _pdf_locators(pages),
        tuple(pages),
        assess_pages(pages, min_page_chars=20, quality_floor=0.35),
    )
    monkeypatch.setattr(extract, "extract", lambda *args, **kwargs: extracted)
    endpoint = providers.ResolvedProvider("test", "http://fixture", "test", None, True)
    monkeypatch.setattr(providers, "resolve", lambda task: endpoint)
    monkeypatch.setattr(
        extract,
        "rasterize_pages_with_ids",
        lambda *args, pages, **kwargs: [
            RasterizedPage(index, bytes([index])) for index in pages
        ],
    )
    requested: list[tuple[int, ...]] = []
    failed = True

    def recognize(task, prompt, *, images, **kwargs):
        with generation.operation() as operation:
            operation.endpoints[providers.task_class(task).value] = endpoint
        requested.append(tuple(image[0] for image in images))
        if failed and len(images) == 1 and images[0] == b"\x02":
            raise ProviderRequestRejectedError("fixture: second page unavailable")
        text = "Recognized material contains enough text to index."
        # Force the same per-page recovery path the real model uses after a bad split.
        return GenerationResult(text, endpoint.model, 1, 1, endpoint.name)

    monkeypatch.setattr(orchestrator.provider, "generate", recognize)
    stored = _upload(course_id, b"fixture")
    with connection() as conn:
        orchestrator.run_ingestion(conn, stored.source_id, refresh_graph=False)
        assert requested == [(1, 2), (1,), (2,)]
        assert conn.execute("SELECT page_index FROM ocr_checkpoints").fetchall() == [
            {"page_index": 1}
        ]

        requested.clear()
        failed = False
        assert sources_repo.reindex_source(course_id, stored.source_id)
        orchestrator.run_ingestion(conn, stored.source_id, refresh_graph=False)
        assert requested == [(2,)]
        assert conn.execute("SELECT * FROM ocr_checkpoints").fetchall() == []
        assert (
            conn.execute("SELECT pages_ocr FROM source_indexes").fetchone()["pages_ocr"]
            == 2
        )


def test_ocr_batches_continue_after_failure_and_keep_rendered_page_ids(
    monkeypatch,
) -> None:
    pages = ["", "", "", ""]
    report = assess_pages(pages, min_page_chars=20, quality_floor=0.35)
    extracted = ExtractedSource(
        _join_pages(pages), _pdf_locators(pages), tuple(pages), report
    )
    source = orchestrator.SourceRow(uuid4(), uuid4(), "text/plain", "identity")
    handlers = orchestrator.IngestionHandlers(
        None, source, ocr_max_pages=4, ocr_scale=1, ocr_batch_pages=2
    )
    handlers.extracted = extracted
    handlers.needs_ocr = True
    calls = []

    def render(*args, pages, **kwargs):
        return [RasterizedPage(index, b"png") for index in pages]

    def generate(*args, **kwargs):
        calls.append(1)
        if len(calls) == 1:
            raise ProviderRequestRejectedError("batch rejected")
        return GenerationResult(
            "third page words clearly recognized\n---\n"
            "fourth page words clearly recognized",
            "test",
            1,
            1,
        )

    monkeypatch.setattr(extract, "rasterize_pages_with_ids", render)
    monkeypatch.setattr(orchestrator.provider, "generate", generate)
    with pytest.raises(StageWarning, match="pages 1, 2 could not be read"):
        handlers.ocr()
    assert calls == [1, 1]
    assert handlers.extracted.page_texts == (
        "",
        "",
        "third page words clearly recognized",
        "fourth page words clearly recognized",
    )


def test_missing_rendered_page_id_does_not_shift_ocr_text(monkeypatch) -> None:
    pages = ["", "", ""]
    extracted = ExtractedSource(
        _join_pages(pages),
        _pdf_locators(pages),
        tuple(pages),
        assess_pages(pages, min_page_chars=20, quality_floor=0.35),
    )
    source = orchestrator.SourceRow(uuid4(), uuid4(), "text/plain", "identity")
    handlers = orchestrator.IngestionHandlers(
        None, source, ocr_max_pages=3, ocr_scale=1, ocr_batch_pages=3
    )
    handlers.extracted = extracted
    handlers.needs_ocr = True
    monkeypatch.setattr(
        extract,
        "rasterize_pages_with_ids",
        lambda *args, **kwargs: [RasterizedPage(0, b"a"), RasterizedPage(2, b"c")],
    )
    monkeypatch.setattr(
        orchestrator.provider,
        "generate",
        lambda *args, **kwargs: GenerationResult(
            "first rendered page recognized clearly\n---\n"
            "third rendered page recognized clearly",
            "test",
            1,
            1,
        ),
    )
    with pytest.raises(StageWarning, match="unresolved pages 2"):
        handlers.ocr()
    assert handlers.extracted.page_texts == (
        "first rendered page recognized clearly",
        "",
        "third rendered page recognized clearly",
    )


def test_ocr_reprompts_with_smaller_batches_after_output_truncation(
    monkeypatch,
) -> None:
    source = orchestrator.SourceRow(uuid4(), uuid4(), "text/plain", "identity")
    handlers = orchestrator.IngestionHandlers(
        None, source, ocr_max_pages=8, ocr_scale=1, ocr_batch_pages=4
    )
    pages = [RasterizedPage(index, str(index).encode()) for index in range(8)]
    calls = []

    def generate(*args, images, **kwargs):
        calls.append(tuple(images))
        if len(images) > 2 or images == [b"0", b"1"]:
            raise ModelOutputTruncatedError("length", partial_text="discard this")
        return GenerationResult(
            "\n---\n".join(f"Complete page {image.decode()}" for image in images),
            "test",
            1,
            1,
        )

    monkeypatch.setattr(orchestrator.provider, "generate", generate)
    recognized = {}
    failures = []
    handlers._recognize_batch(pages[:4], recognized, failures)
    handlers._recognize_batch(pages[4:], recognized, failures)
    assert [len(batch) for batch in calls] == [4, 2, *([1] * 8)]
    assert recognized == {index: f"Complete page {index}" for index in range(8)}
    assert failures == []


def test_ocr_retries_only_the_transient_failed_batch(monkeypatch) -> None:
    pages = [""]
    extracted = ExtractedSource(
        "",
        _pdf_locators(pages),
        tuple(pages),
        assess_pages(pages, min_page_chars=20, quality_floor=0.35),
    )
    source = orchestrator.SourceRow(uuid4(), uuid4(), "text/plain", "identity")
    delays = []
    handlers = orchestrator.IngestionHandlers(
        None,
        source,
        ocr_max_pages=1,
        ocr_scale=1,
        ocr_batch_pages=1,
        ocr_max_attempts=2,
        retry_backoff_seconds=0.25,
        sleeper=delays.append,
    )
    handlers.extracted = extracted
    handlers.needs_ocr = True
    monkeypatch.setattr(
        extract,
        "rasterize_pages_with_ids",
        lambda *args, **kwargs: [RasterizedPage(0, b"png")],
    )
    calls = []

    def generate(*args, **kwargs):
        calls.append(1)
        if len(calls) == 1:
            raise ProviderUnavailableError(
                "could not reach provider endpoint", transient=True
            )
        return GenerationResult(
            "A legible page transcript with sufficient words.", "test", 1, 1
        )

    monkeypatch.setattr(orchestrator.provider, "generate", generate)
    handlers.ocr()
    assert calls == [1, 1]
    assert delays == [0.25]
    assert handlers.extracted.page_texts == (
        "A legible page transcript with sufficient words.",
    )


def test_worker_records_failures_without_zombies(course_id: UUID) -> None:
    stored = _upload(course_id, b"PK\x03\x04junk", mime_type="application/zip")
    attempted, succeeded = worker.process_batch(limit=10)
    assert (attempted, succeeded) == (1, 0)
    assert _source_status(stored.source_id) == "failed"
    assert _queue_row(stored.source_id) is None
    with connection() as conn:
        message = conn.execute(
            "SELECT error_message FROM sources WHERE source_id = ?",
            (stored.source_id,),
        ).fetchone()["error_message"]
    assert "no text extraction handler" in message, "the user sees the real cause"


def test_ocr_byte_budget_splits_requests_without_shifting_page_identity(
    monkeypatch,
) -> None:
    handlers = orchestrator.IngestionHandlers(
        None,
        orchestrator.SourceRow(uuid4(), uuid4(), "application/pdf", "identity"),
        ocr_max_pages=4,
        ocr_scale=1,
        ocr_max_request_image_bytes=150,
    )
    calls = []

    def generate(*args, images, **kwargs):
        calls.append(images)
        return GenerationResult(f"Transcript {len(calls)}", "test", 1, 1)

    monkeypatch.setattr(orchestrator.provider, "generate", generate)
    recognized, failures = {}, []
    handlers._recognize_batch(
        [
            RasterizedPage(2, b"one"),
            RasterizedPage(7, b"two"),
            RasterizedPage(9, b"x" * 100),
        ],
        recognized,
        failures,
    )
    assert calls == [[b"one"], [b"two"]]
    assert recognized == {2: "Transcript 1", 7: "Transcript 2"}
    assert "page 10 exceeds" in failures[0]


def test_worker_requeue_after_failure(course_id: UUID) -> None:
    stored = _upload(course_id, b"PK\x03\x04junk", mime_type="application/zip")
    worker.process_batch(limit=10)
    with connection() as conn:
        assert runs.requeue_failed_source(conn, stored.source_id, course_id)
        conn.commit()
    attempted, _succeeded = worker.process_batch(limit=10)
    assert attempted == 1
    with connection() as conn:
        run_count = conn.execute(
            "SELECT COUNT(*) AS n FROM ingestion_runs WHERE source_id = ?",
            (stored.source_id,),
        ).fetchone()["n"]
    assert run_count == 2, "requeue must produce a second run"


def test_indexing_does_not_write_course_or_core_memory(course_id: UUID) -> None:
    with connection() as conn:
        before = conn.execute(
            "SELECT * FROM course_memories WHERE course_id = ?", (course_id,)
        ).fetchone()
    _upload(course_id, body=b"Limits and derivatives are course facts " * 50)
    assert worker.process_batch(limit=10) == (1, 1)
    with connection() as conn:
        after = conn.execute(
            "SELECT * FROM course_memories WHERE course_id = ?", (course_id,)
        ).fetchone()
        observations = conn.execute(
            "SELECT count(*) AS n FROM learning_observations"
        ).fetchone()
        core = conn.execute(
            "SELECT count(*) AS n FROM core_method_observations"
        ).fetchone()
    assert after == before
    assert observations["n"] == 0 and core["n"] == 0


def test_stale_claims_are_released(course_id: UUID) -> None:
    """A laptop that slept or crashed mid-run: the claim ages out and the
    source becomes claimable again."""
    stored = _upload(course_id)
    with connection() as conn:
        assert len(runs.claim_pending_sources(conn, limit=1)) == 1
        conn.commit()
    _set_claim(stored.source_id, LONG_AGO, None)
    assert len(_release_and_claim()) == 1


def test_live_run_is_never_reclaimed(course_id: UUID) -> None:
    """The heartbeat fence: a fresh heartbeat protects a claim however old
    the claim itself is — a slow-but-alive run is never re-claimed."""
    stored = _upload(course_id)
    with connection() as conn:
        runs.claim_pending_sources(conn, limit=1)
        conn.commit()
    _set_claim(stored.source_id, LONG_AGO, datetime.now(UTC))
    assert _release_and_claim() == []


def test_stale_sweep_clears_heartbeat(course_id: UUID) -> None:
    stored = _upload(course_id)
    with connection() as conn:
        runs.claim_pending_sources(conn, limit=1)
        conn.commit()
    _set_claim(stored.source_id, LONG_AGO, datetime.now(UTC) - timedelta(hours=2))
    with connection() as conn:
        worker._release_stale_claims(conn)
        conn.commit()
    row = _queue_row(stored.source_id)
    assert row["claimed_at"] is None and row["heartbeat_at"] is None


def test_upload_wakes_the_worker_immediately() -> None:
    """wakeup() is called from API threads; it must reach the worker's
    loop (thread-safely) and end its sleep well before the poll interval."""

    async def scenario() -> float:
        stop = asyncio.Event()
        loop = asyncio.get_running_loop()
        passes: list[float] = []
        original = worker.process_batch

        def counting_batch(*args, **kwargs):
            passes.append(loop.time())
            return original(*args, **kwargs)

        worker.process_batch = counting_batch
        try:
            task = asyncio.create_task(worker.run_forever(stop))
            while len(passes) < 1:
                await asyncio.sleep(0.01)
            started = loop.time()
            await asyncio.to_thread(worker.wakeup)
            while len(passes) < 2:
                await asyncio.sleep(0.01)
            elapsed = passes[1] - started
            stop.set()
            await asyncio.wait_for(task, timeout=5)
            return elapsed
        finally:
            worker.process_batch = original

    assert asyncio.run(scenario()) < 2.0


def test_worker_retries_startup_recovery_before_claiming(
    course_id: UUID, monkeypatch: pytest.MonkeyPatch
) -> None:
    source = _upload(course_id)
    _set_claim(source.source_id, datetime.now(UTC), None)
    recover = worker._recover_at_startup
    calls = 0

    def recover_once_busy() -> None:
        nonlocal calls
        calls += 1
        if calls == 1:
            worker.wakeup()
            raise RuntimeError("temporary startup failure")
        recover()

    monkeypatch.setattr(worker, "_recover_at_startup", recover_once_busy)

    async def scenario() -> None:
        stop = asyncio.Event()
        task = asyncio.create_task(worker.run_forever(stop))
        try:
            async with asyncio.timeout(5):
                while _source_status(source.source_id) != "indexed":
                    await asyncio.sleep(0.01)
        finally:
            stop.set()
            await asyncio.wait_for(task, timeout=5)

    asyncio.run(scenario())
    assert calls == 2
    assert _queue_row(source.source_id) is None


def test_startup_recovery_releases_a_live_looking_claim(course_id: UUID) -> None:
    """The user closes the app mid-ingest: the claim's heartbeat is seconds
    old, so the stale fence would wait half an hour. At startup nothing can
    be running, so the claim is released at once and the dead run closed."""
    stored = _upload(course_id)
    with connection() as conn:
        assert len(runs.claim_pending_sources(conn, limit=1)) == 1
        conn.execute(
            "INSERT INTO ingestion_runs (run_id, source_id, pipeline_version,"
            " status) VALUES (?, ?, 'v', 'running')",
            (uuid4(), stored.source_id),
        )
        conn.commit()
    _set_claim(stored.source_id, datetime.now(UTC), datetime.now(UTC))
    assert _release_and_claim() == []  # the stale fence alone would not help

    with connection() as conn:
        assert worker.recover_interrupted_runs(conn) == 1
        conn.commit()

    with connection() as conn:
        run = conn.execute(
            "SELECT status, error_message FROM ingestion_runs"
        ).fetchone()
    assert run["status"] == "failed" and "interrupted" in run["error_message"]
    assert worker.process_batch(limit=10) == (1, 1)
    assert _source_status(stored.source_id) == "indexed"


def test_source_lost_to_repeated_crashes_fails_instead_of_spinning(
    course_id: UUID,
) -> None:
    """Once a queue row has burned every claim it is never claimable again;
    it must surface as a failed source (Retry works), not "processing"
    forever."""
    stored = _upload(course_id)
    with connection() as conn:
        conn.execute(
            "UPDATE pending_ingestion SET claimed_runs = claimed_runs_max"
            " WHERE source_id = ?",
            (stored.source_id,),
        )
        conn.commit()
    assert worker.process_batch(limit=10) == (0, 0)
    assert _source_status(stored.source_id) == "failed"
    assert _queue_row(stored.source_id) is None
    with connection() as conn:
        assert runs.requeue_failed_source(conn, stored.source_id, course_id)
        conn.commit()
    assert worker.process_batch(limit=10) == (1, 1)
    assert _source_status(stored.source_id) == "indexed"


def test_run_forever_recovers_interrupted_claims_at_startup(course_id: UUID) -> None:
    stored = _upload(course_id)
    with connection() as conn:
        runs.claim_pending_sources(conn, limit=1)
        conn.commit()

    async def scenario() -> None:
        stop = asyncio.Event()
        task = asyncio.create_task(worker.run_forever(stop))
        for _ in range(500):
            if _source_status(stored.source_id) == "indexed":
                break
            await asyncio.sleep(0.02)
        stop.set()
        await asyncio.wait_for(task, timeout=5)

    asyncio.run(scenario())
    assert _source_status(stored.source_id) == "indexed"
