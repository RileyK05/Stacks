"""Work the user waits on opts out of OS throttling, and only while it runs."""

from __future__ import annotations

import io
import threading
from uuid import UUID

import pytest
from src.backend.common import courses_repo, power, provider, sources_repo
from src.backend.common.encoders import encoder_threads
from src.backend.common.schemas.base import SourceType
from src.backend.ingest import worker
from src.backend.runtime import server
from src.backend.runtime.config import load_runtime_config


@pytest.fixture
def applied(monkeypatch: pytest.MonkeyPatch) -> list[bool]:
    calls: list[bool] = []
    monkeypatch.setattr(power, "_apply", lambda *, fast: calls.append(fast))
    monkeypatch.setattr(power, "_battery_saver_on", lambda: False)
    return calls


def test_nested_work_opts_out_once_and_restores_at_the_end(
    applied: list[bool],
) -> None:
    with power.user_waiting():
        with power.user_waiting():
            assert applied == [True]
        assert applied == [True]
    assert applied == [True, False]
    assert power._WAITING == 0


def test_a_failure_still_hands_the_choice_back(applied: list[bool]) -> None:
    with pytest.raises(RuntimeError), power.user_waiting():
        raise RuntimeError("encoder failed")
    assert applied == [True, False]
    assert power._WAITING == 0


def test_battery_saver_keeps_the_os_in_charge(
    applied: list[bool], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(power, "_battery_saver_on", lambda: True)
    with power.user_waiting():
        pass
    assert applied == [False, False]


def test_overlapping_threads_share_one_opt_out(applied: list[bool]) -> None:
    inside = threading.Barrier(2)
    leave = threading.Event()

    def work() -> None:
        with power.user_waiting():
            inside.wait(timeout=10)
            assert leave.wait(timeout=10)

    workers = [threading.Thread(target=work) for _ in range(2)]
    for thread in workers:
        thread.start()
    try:
        assert power._WAITING in (1, 2)
    finally:
        leave.set()
        for thread in workers:
            thread.join(timeout=10)
    assert applied == [True, False]


def test_the_real_calls_never_raise() -> None:
    power._apply(fast=True)
    power._apply(fast=False)
    assert isinstance(power._battery_saver_on(), bool)


def test_encoder_calls_run_at_full_speed(applied: list[bool]) -> None:
    provider.embed_query("what limits population growth?")
    assert applied == [True, False]


def test_indexing_runs_at_full_speed(
    course_id: UUID, applied: list[bool], monkeypatch: pytest.MonkeyPatch
) -> None:
    seen: list[int] = []
    ingest = worker._ingest_claimed

    def watched(source_id: UUID) -> bool:
        seen.append(power._WAITING)
        return ingest(source_id)

    monkeypatch.setattr(worker, "_ingest_claimed", watched)
    sources_repo.upload_source(
        course_id,
        filename="notes.txt",
        mime_type="text/plain",
        source_type=SourceType.NOTES,
        stream=io.BytesIO(
            b"Week 1. Carrying capacity bounds how far a population can grow, "
            b"and the logistic curve flattens as it is approached."
        ),
    )
    assert worker.process_batch(limit=5) == (1, 1)
    assert seen and all(depth >= 1 for depth in seen)
    assert power._WAITING == 0
    assert applied[0] is True and applied[-1] is False


@pytest.fixture
def course_id() -> UUID:
    return courses_repo.create_course("Intro to Ecology").course_id


def test_encoder_threads_default_to_half_the_cores(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr("os.cpu_count", lambda: 8)
    assert encoder_threads() == 4
    assert encoder_threads(3) == 3
    monkeypatch.setattr("os.cpu_count", lambda: 1)
    assert encoder_threads() == 1


def test_llama_server_splits_generation_and_prompt_threads(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    config = load_runtime_config().llama_cpp
    monkeypatch.setattr("os.cpu_count", lambda: 8)
    assert server.thread_counts(config) == (4, 7)
    assert server.thread_counts(config.model_copy(update={"threads": 6})) == (6, 7)
    assert server.thread_counts(
        config.model_copy(update={"threads": 2, "threads_batch": 3})
    ) == (2, 3)
    monkeypatch.setattr("os.cpu_count", lambda: 1)
    assert server.thread_counts(config) == (1, 1)
