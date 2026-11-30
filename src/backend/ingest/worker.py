"""The ingestion worker: drains pending_ingestion on a loop.

Claims queue rows by persistent state transition (claimed_at — decision
008 review's fix; row locks evaporate at the pipeline's first commit, so
claims must survive it). Each claimed source runs the full pipeline via
`run_ingestion`; on either terminal outcome the queue row is cleared and
history recorded with the ORIGINAL queued_at (the call-order contract:
history must be written before the queue row is deleted).

Stale-claim recovery: rows claimed by a crashed worker become
re-claimable after STALE_CLAIM_AFTER; the claimed_runs counter is the
inspectable signal of how often that has happened (released claims are
logged, so the event is visible without querying).
"""

from __future__ import annotations

import asyncio
import contextvars
import logging
import threading
import time
from collections.abc import Callable
from contextlib import AbstractContextManager, nullcontext
from datetime import UTC, datetime, timedelta
from uuid import UUID

from src.backend import ports
from src.backend.common import power, syllabus_sync
from src.backend.common.db import Connection, connection
from src.backend.common.queries import get
from src.backend.ingest import runs
from src.backend.ingest.config import load_ingestion_config
from src.backend.ingest.orchestrator import refresh_course_graph, run_ingestion
from src.backend.ingest.pipeline import IngestionPipelineError
from src.backend.ports.actor import Actor, bind, system_scope

logger = logging.getLogger(__name__)

_FILE = "ingestion"

BATCH_SIZE = 5
STALE_CLAIM_AFTER = timedelta(minutes=30)


def process_batch(
    limit: int = BATCH_SIZE,
    *,
    should_stop: Callable[[], bool] | None = None,
) -> tuple[int, int]:
    """Ingest up to `limit` queued sources, claiming one at a time.
    Returns (attempted, succeeded). Failures are already
    recorded by run_ingestion (run ledger + source status + queue
    cleared); this loop counts them and cleans up on unexpected errors.

    `should_stop` is checked between rounds so shutdown does not wait for
    the whole queue to drain. This runs via asyncio.to_thread, and a
    thread cannot be cancelled — without the check, cancelling the task at
    lifespan shutdown returns immediately while the thread keeps draining,
    holding the process open for an unbounded time on a large backlog."""
    attempted = 0
    succeeded = 0
    changed_courses: dict[UUID, UUID | None] = {}
    try:
        while attempted < limit and (should_stop is None or not should_stop()):
            # Claiming spans every owner's queue (the system scope); the job
            # itself then runs as the source's owner, so row-level security
            # applies to everything it reads and writes (web edition). On
            # the desktop both are the one local owner.
            with system_scope(), connection() as conn:
                _release_stale_claims(conn)
                _fail_exhausted_claims(conn)
                claimed = runs.claim_pending_sources(conn, limit=1)
                conn.commit()
            if not claimed:
                break
            row = claimed[0]
            attempted += 1
            source_id = row["source_id"]
            owner = row.get("owner_id")
            started = time.monotonic()
            logger.info("indexing source %s", source_id)
            # Someone is watching this source's progress: run it at full
            # speed rather than on throttled efficiency cores.
            with power.user_waiting(), _as_owner(owner):
                indexed = _ingest_claimed(source_id)
            if indexed:
                succeeded += 1
                changed_courses[row["course_id"]] = owner
                logger.info(
                    "indexed source %s in %.1fs", source_id, time.monotonic() - started
                )
    finally:
        with power.user_waiting():
            for course_id, owner in changed_courses.items():
                with _as_owner(owner):
                    refresh_course_graph(course_id)
                    syllabus_sync.refresh_safely(course_id)
    return attempted, succeeded


def _as_owner(owner: UUID | None) -> AbstractContextManager[object]:
    """Run a job as its owner. Unowned rows (none after migration 036) run
    unbound, as before."""
    if owner is None:
        return nullcontext()
    return bind(
        Actor(
            owner_id=UUID(str(owner)),
            edition=ports.active().name,
            authenticated_by="system",
        )
    )


def _recover_at_startup() -> None:
    with connection() as conn:
        recover_interrupted_runs(conn)
        conn.commit()


def _ingest_claimed(source_id: UUID) -> bool:
    """Run one claimed source. Returns True on success. On pipeline
    failure the ledger already records everything. On unexpected errors
    the claim is cleaned up so the row is not stranded."""
    heartbeat_stop = threading.Event()

    def heartbeat() -> None:
        while not heartbeat_stop.wait(STALE_CLAIM_AFTER.total_seconds() / 3):
            try:
                with connection() as conn:
                    conn.execute(
                        get(_FILE, "heartbeat_claim"), {"source_id": source_id}
                    )
                    conn.commit()
            except Exception:
                logger.exception("could not heartbeat ingestion %s", source_id)

    # The heartbeat runs in a copy of this job's context, so it acts for the
    # same owner: a bare thread starts unbound, and on Postgres an unbound
    # heartbeat would touch no row and let the claim go stale mid-run.
    heartbeat_thread = threading.Thread(
        target=contextvars.copy_context().run, args=(heartbeat,), daemon=True
    )
    heartbeat_thread.start()
    try:
        with connection() as conn:
            run_ingestion(conn, source_id, refresh_graph=False)
            return True
    except IngestionPipelineError:
        logger.warning(
            "ingestion failed for source %s (recorded in run ledger)",
            source_id,
        )
        return False
    except Exception:
        logger.exception("ingestion worker error for source %s", source_id)
        _cleanup_orphaned_claim(source_id)
        return False
    finally:
        heartbeat_stop.set()
        heartbeat_thread.join()


def recover_interrupted_runs(conn: Connection) -> int:
    """App-startup recovery: release every claim and close every run the
    previous process left open. This process is the only worker, so a claim
    that exists at startup is by definition dead — leaving it to the
    heartbeat fence would strand a file the user saw "processing" when they
    closed the app for STALE_CLAIM_AFTER, with nothing running. Returns
    the number of claims released. Caller commits."""
    conn.execute(get(_FILE, "fail_interrupted_stage_runs"))
    conn.execute(get(_FILE, "fail_interrupted_runs"))
    released = conn.execute(get(_FILE, "release_all_claims")).rowcount
    if released > 0:
        logger.warning(
            "re-queued %s ingestion(s) interrupted by the last exit", released
        )
    return released


def _fail_exhausted_claims(conn: Connection) -> None:
    """A source claimed and lost `claimed_runs_max` times (the process died
    each time — a file that crashes the parser) is never claimable again.
    Mark it failed so the file browser offers Retry instead of a spinner
    that never ends. Caller commits."""
    for row in conn.execute(get(_FILE, "exhausted_claims")).fetchall():
        message = (
            "indexing was interrupted repeatedly (the app closed or crashed "
            "while reading this file); use Retry to try again"
        )
        runs.mark_source_failed(conn, row["source_id"], message)
        runs.record_history(
            conn, row["source_id"], row["course_id"], "failed", row["queued_at"]
        )
        runs.clear_pending_source(conn, row["source_id"])


def _release_stale_claims(conn: Connection) -> None:
    """Re-claim rows whose claim is older than the stale threshold (the
    previous worker crashed mid-run). The claimed_runs counter increments
    on the next claim, keeping the event inspectable."""
    threshold = datetime.now(UTC) - STALE_CLAIM_AFTER
    cursor = conn.execute(get(_FILE, "release_stale_claims"), {"threshold": threshold})
    if cursor.rowcount > 0:
        logger.warning(
            "released %s stale ingestion claim(s) older than %s",
            cursor.rowcount,
            STALE_CLAIM_AFTER,
        )


def _cleanup_orphaned_claim(source_id: UUID) -> None:
    """Unexpected failure (not IngestionPipelineError): run_ingestion may
    not have reached its failure audit. Mark the source failed with the
    generic reason and clear the queue row so the row is not stranded."""
    try:
        with connection() as conn:
            queued_at = runs.queued_at_for(conn, source_id)
            runs.mark_source_failed(
                conn, source_id, "worker error: unhandled exception"
            )
            row = conn.execute(
                get(_FILE, "source_row"), {"source_id": source_id}
            ).fetchone()
            run = runs.latest_run_for_source(conn, source_id)
            if run is not None and run.status.value in {"pending", "running"}:
                runs.mark_run_failed_direct(
                    conn, run.run_id, "worker error: unhandled exception"
                )
            if row is not None and queued_at is not None:
                runs.record_history(
                    conn, source_id, row["course_id"], "failed", queued_at
                )
            runs.clear_pending_source(conn, source_id)
            conn.commit()
    except Exception:
        logger.exception("could not clean up claim for source %s", source_id)


WAKEUP: asyncio.Event | None = None
_LOOP: asyncio.AbstractEventLoop | None = None


def wakeup() -> None:
    """Called by the upload path after enqueueing so the worker polls
    immediately instead of waiting out the interval (review catch #7).
    Upload handlers run on FastAPI's threadpool, and asyncio.Event is not
    thread-safe, so the set is scheduled onto the worker's loop. A no-op
    when no worker loop is running (tests, the standalone entrypoint)."""
    event, loop = WAKEUP, _LOOP
    if event is None or loop is None or loop.is_closed():
        return
    try:
        loop.call_soon_threadsafe(event.set)
    except RuntimeError:
        if not loop.is_closed():
            raise


async def run_forever(stop: asyncio.Event) -> None:
    global WAKEUP, _LOOP
    interval = load_ingestion_config().poll_interval_seconds
    wake = asyncio.Event()
    WAKEUP = wake
    _LOOP = asyncio.get_running_loop()
    recovered = False
    try:
        while not stop.is_set():
            # Keep wakeups that arrive during a pass.
            wake.clear()
            try:
                if not recovered:
                    await asyncio.to_thread(_recover_at_startup)
                    recovered = True
                attempted, _ = await asyncio.to_thread(
                    process_batch, should_stop=stop.is_set
                )
                if attempted >= BATCH_SIZE:
                    continue
            except Exception:
                logger.exception("ingestion worker pass failed")
            waiters = (
                asyncio.create_task(stop.wait()),
                asyncio.create_task(wake.wait()),
            )
            try:
                await asyncio.wait(
                    waiters, timeout=interval, return_when=asyncio.FIRST_COMPLETED
                )
            finally:
                for waiter in waiters:
                    waiter.cancel()
                await asyncio.gather(*waiters, return_exceptions=True)
    finally:
        WAKEUP = None
        _LOOP = None


def main() -> None:
    """Standalone worker process entrypoint (review catch #8): run with
    `.venv/Scripts/python -m src.backend.ingest.worker` to drain the
    queue outside the API process. Polls until Ctrl+C."""
    logging.basicConfig(level=logging.INFO)
    logger.info("ingestion worker starting (standalone)")
    try:
        while True:
            try:
                attempted, succeeded = process_batch()
                if attempted:
                    logger.info(
                        "worker pass: %s attempted, %s succeeded",
                        attempted,
                        succeeded,
                    )
                if attempted >= BATCH_SIZE:
                    continue
            except Exception:
                logger.exception("ingestion worker pass failed")
            time.sleep(load_ingestion_config().poll_interval_seconds)
    except KeyboardInterrupt:
        logger.info("ingestion worker stopped")


if __name__ == "__main__":
    main()
