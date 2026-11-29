"""The in-process encoders are freed after sitting idle, never mid-use."""

from __future__ import annotations

import threading
from typing import Any

import pytest
from src.backend.common import provider
from src.backend.common.embeddings_config import load_embedding_policy


class _BlockingModel:
    """A fake encoder whose encode() waits until the test lets it finish."""

    def __init__(self, dimension: int) -> None:
        self.dimension = dimension
        self.started = threading.Event()
        self.finish = threading.Event()

    def get_embedding_dimension(self) -> int:
        return self.dimension

    def encode(self, texts: list[str], **_: Any) -> list[list[float]]:
        self.started.set()
        assert self.finish.wait(timeout=10)
        return [[1.0] * self.dimension for _ in texts]


def _install(monkeypatch: pytest.MonkeyPatch, model: Any) -> None:
    policy = load_embedding_policy()
    monkeypatch.setattr(
        provider,
        "_EMBEDDING_BACKEND",
        provider._EmbedBackend(model=model, policy=policy),
    )


def test_idle_encoders_are_released_and_load_again_on_next_use(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    provider.embed_query("warm the model")  # the autouse fake backend
    monkeypatch.setattr(provider, "_RERANKER", object())
    monkeypatch.setattr(provider, "_RERANKER_NAME", "reranker")

    assert not provider.release_idle_encoders(idle_seconds=3600)
    assert provider._EMBEDDING_BACKEND is not None

    assert provider.release_idle_encoders(idle_seconds=0)
    assert provider._EMBEDDING_BACKEND is None
    assert provider._RERANKER is None and provider._RERANKER_NAME is None
    # Nothing left to free.
    assert not provider.release_idle_encoders(idle_seconds=0)

    loads: list[bool] = []
    model = _BlockingModel(load_embedding_policy().dimension)
    model.finish.set()

    def load(*, installed_only: bool = False) -> provider._EmbedBackend:
        loads.append(installed_only)
        _install(monkeypatch, model)
        assert provider._EMBEDDING_BACKEND is not None
        return provider._EMBEDDING_BACKEND

    monkeypatch.setattr(provider, "_load_embedding_backend_locked", load)
    assert len(provider.embed_query("after the release")) == model.dimension
    assert loads == [False]


def test_an_encoder_in_use_is_never_released(monkeypatch: pytest.MonkeyPatch) -> None:
    model = _BlockingModel(load_embedding_policy().dimension)
    _install(monkeypatch, model)
    worker = threading.Thread(target=provider.embed_chunks, args=(["a long pass"],))
    worker.start()
    try:
        assert model.started.wait(timeout=10)
        assert not provider.release_idle_encoders(idle_seconds=0)
        assert provider._EMBEDDING_BACKEND is not None
    finally:
        model.finish.set()
        worker.join(timeout=10)
    assert provider.release_idle_encoders(idle_seconds=0)


def test_a_failed_call_still_ends_its_use(monkeypatch: pytest.MonkeyPatch) -> None:
    class Broken(_BlockingModel):
        def encode(self, texts: list[str], **_: Any) -> list[list[float]]:
            raise RuntimeError("inference failed")

    _install(monkeypatch, Broken(load_embedding_policy().dimension))
    with pytest.raises(RuntimeError):
        provider.embed_query("boom")
    assert provider._ENCODERS_IN_USE == 0
    assert provider.release_idle_encoders(idle_seconds=0)


def test_the_idle_window_is_configured() -> None:
    assert load_embedding_policy().release_after_idle_seconds == 300


def test_the_boundary_section_does_not_replace_the_search_model() -> None:
    """The boundary screen has its own model and dimension in the same
    config file; merging that section must not overwrite the search
    embedder's identity."""
    policy = load_embedding_policy()
    assert policy.model == "ibm-granite/granite-embedding-english-r2"
    assert policy.dimension == 768
    assert policy.boundary_model == "Xenova/all-MiniLM-L6-v2"
    assert policy.boundary_dimension == 384
    assert policy.boundary_enabled is True
