"""Encoders run on a GPU when one works and fall back to the CPU otherwise."""

from __future__ import annotations

import json
import time
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import numpy as np
import pytest
from src.backend.common import accelerators, encoders, onnx_graph
from src.backend.common.accelerators import CPU, DIRECTML, Placement
from src.backend.common.accelerators import candidates as real_candidates
from src.backend.common.onnx_graph import bytes_field, int_field

# -- the Gelu rewrite ---------------------------------------------------------


def _value_info(name: str) -> bytes:
    dim = bytes_field(1, int_field(1, 5))  # TensorShapeProto.dim { dim_value: 5 }
    tensor = int_field(1, 1) + bytes_field(2, dim)  # elem_type FLOAT, shape
    return bytes_field(1, name.encode()) + bytes_field(2, bytes_field(1, tensor))


def _gelu_model(*, approximate: str | None = None, domain: str = "") -> bytes:
    gelu = onnx_graph.node("Gelu", ["x"], ["y"], "activation")
    if approximate is not None:
        attribute = (
            bytes_field(1, b"approximate")
            + bytes_field(4, approximate.encode())
            + int_field(20, 3)  # AttributeProto.type STRING
        )
        gelu += bytes_field(5, attribute)
    if domain:
        gelu += bytes_field(7, domain.encode())
    graph = (
        bytes_field(1, gelu)
        + bytes_field(2, b"tiny")
        + bytes_field(11, _value_info("x"))
        + bytes_field(12, _value_info("y"))
    )
    opset = bytes_field(1, b"") + int_field(2, 21)
    return int_field(1, 10) + bytes_field(8, opset) + bytes_field(7, graph)


def _run(model: bytes, x: np.ndarray) -> np.ndarray:
    import onnxruntime as ort

    session = ort.InferenceSession(model, providers=[CPU])
    return np.asarray(session.run(None, {"x": x})[0])


def test_exact_gelu_becomes_erf_with_the_same_output() -> None:
    model = _gelu_model()
    rewritten, count = onnx_graph.rewrite_exact_gelu(model)
    assert count == 1 and b"Gelu" not in rewritten and b"Erf" in rewritten
    x = np.asarray([-3.0, -0.5, 0.0, 0.7, 4.0], dtype=np.float32)
    np.testing.assert_allclose(_run(rewritten, x), _run(model, x), atol=1e-6)
    # Nothing left to rewrite the second time.
    assert onnx_graph.rewrite_exact_gelu(rewritten) == (rewritten, 0)


@pytest.mark.parametrize(
    "model",
    [_gelu_model(approximate="tanh"), _gelu_model(domain="com.microsoft")],
    ids=["tanh approximation", "other domain"],
)
def test_other_gelus_are_left_alone(model: bytes) -> None:
    assert onnx_graph.rewrite_exact_gelu(model) == (model, 0)


def test_explicit_exact_gelu_is_rewritten() -> None:
    assert onnx_graph.rewrite_exact_gelu(_gelu_model(approximate="none"))[1] == 1


def test_the_gpu_graph_is_written_once_beside_the_model(tmp_path: Path) -> None:
    model = tmp_path / "model.onnx"
    model.write_bytes(_gelu_model())
    first = encoders._gpu_model_path(model)
    assert first != model and first.parent == model.parent
    stamp = first.stat().st_mtime_ns
    assert encoders._gpu_model_path(model) == first
    assert first.stat().st_mtime_ns == stamp
    plain = tmp_path / "plain.onnx"
    plain.write_bytes(_gelu_model(approximate="tanh"))
    assert encoders._gpu_model_path(plain) == plain


# -- choosing a device --------------------------------------------------------


def _device(provider: str, description: str, **metadata: str) -> Any:
    hardware = SimpleNamespace(
        type="OrtHardwareDeviceType.GPU",
        vendor="Vendor",
        metadata={"Description": description, **metadata},
    )
    return SimpleNamespace(ep_name=provider, device=hardware)


def test_vendor_runtimes_come_before_directml() -> None:
    found = real_candidates(
        available=lambda: [
            CPU,
            DIRECTML,
            "ROCMExecutionProvider",
            "CUDAExecutionProvider",
        ],
        devices=lambda: [_device(DIRECTML, "Radeon 780M")],
    )
    assert [p.provider for p in found] == [
        "CUDAExecutionProvider",
        "ROCMExecutionProvider",
        DIRECTML,
    ]
    assert found[-1].device == "Radeon 780M"


def test_directml_needs_a_hardware_gpu(monkeypatch: pytest.MonkeyPatch) -> None:
    software_only = real_candidates(
        available=lambda: [CPU, DIRECTML],
        devices=lambda: [
            SimpleNamespace(
                ep_name=CPU,
                device=SimpleNamespace(type="OrtHardwareDeviceType.CPU", metadata={}),
            )
        ],
    )
    assert software_only == []
    # A build without Windows ML's device list cannot show a hardware GPU.
    import onnxruntime

    monkeypatch.delattr(onnxruntime, "get_ep_devices", raising=False)
    assert real_candidates(available=lambda: [CPU, DIRECTML]) == []


def test_the_preference_picks_between_two_gpus() -> None:
    gpus = [
        _device(DIRECTML, "Arc 140V", Discrete="0", DxgiHighPerformanceIndex="1"),
        _device(
            DIRECTML, "GeForce RTX 4060", Discrete="1", DxgiHighPerformanceIndex="0"
        ),
    ]

    def pick(preference: str) -> str:
        found = real_candidates(
            available=lambda: [DIRECTML], devices=lambda: gpus, preference=preference
        )
        return found[0].device

    assert pick("high_performance") == "GeForce RTX 4060"
    assert pick("minimum_power") == "Arc 140V"
    assert accelerators.provider_options(DIRECTML, "minimum_power") == {
        "device_filter": "gpu",
        "performance_preference": "minimum_power",
    }


def test_a_gpu_that_failed_this_run_is_not_offered_again() -> None:
    accelerators.gpu_failed()
    assert real_candidates(available=lambda: ["CUDAExecutionProvider"]) == []


def test_verdicts_are_remembered_and_failures_retried_later() -> None:
    gpu = Placement(DIRECTML, "Arc 140V")
    assert accelerators.verdict(gpu, "model") is None
    accelerators.remember(gpu, "model", True)
    assert accelerators.verdict(gpu, "model") is True
    accelerators.remember(gpu, "other", False, "output differed")
    assert accelerators.verdict(gpu, "other") is False
    path = accelerators._verdicts_path()
    stored = json.loads(path.read_text(encoding="utf-8"))
    for entry in stored.values():
        entry["at"] = time.time() - accelerators.RETRY_FAILED_AFTER_SECONDS - 1
    path.write_text(json.dumps(stored), encoding="utf-8")
    assert accelerators.verdict(gpu, "other") is None  # a week on: check again
    assert accelerators.verdict(gpu, "model") is True
    path.write_text("not json", encoding="utf-8")
    assert accelerators.verdict(gpu, "model") is None


# -- opening an encoder -------------------------------------------------------


class _Session:
    def __init__(self, provider: str, output: np.ndarray, *, fail: bool = False):
        self.provider = provider
        self.output = output
        self.fail = fail

    def get_providers(self) -> list[str]:
        return [self.provider, CPU]

    def run(self, *_: Any) -> list[np.ndarray]:
        if self.fail:
            raise RuntimeError("device removed")
        return [self.output]


GOOD = np.asarray([[1.0, 0.0], [0.0, 1.0]], dtype=np.float32)
GPU = Placement(DIRECTML, "Arc 140V")


@pytest.fixture
def opened(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> dict[str, Any]:
    """encoders._place with fake sessions; records what was opened."""
    state: dict[str, Any] = {"cpu": 0, "gpu": 0, "gpu_output": GOOD, "actual": DIRECTML}

    def cpu_session(path: Path) -> _Session:
        state["cpu"] += 1
        return _Session(CPU, GOOD)

    def gpu_session(path: Path, provider: str, preference: str) -> _Session:
        state["gpu"] += 1
        if state.get("gpu_raises"):
            raise RuntimeError("no adapter")
        return _Session(state["actual"], state["gpu_output"])

    monkeypatch.setattr(encoders, "_session", cpu_session)
    monkeypatch.setattr(encoders, "_gpu_session", gpu_session)
    monkeypatch.setattr(encoders, "_gpu_model_path", lambda path: path)
    monkeypatch.setattr(accelerators, "candidates", lambda **_: [GPU])

    def place() -> Placement:
        _, placement = encoders._place(
            tmp_path / "model.onnx",
            "model",
            lambda session: session.output,
            encoders._same_vectors,
        )
        return placement

    state["place"] = place
    return state


def test_a_gpu_that_matches_the_cpu_is_used_and_trusted(opened: dict[str, Any]) -> None:
    assert opened["place"]() == GPU
    assert opened["cpu"] == 1  # the one-time comparison
    assert opened["place"]() == GPU
    assert opened["cpu"] == 1  # trusted from then on


def test_a_gpu_with_different_results_is_remembered_and_skipped(
    opened: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    opened["gpu_output"] = GOOD[::-1]
    assert opened["place"]() == accelerators.CPU_PLACEMENT
    tried = opened["gpu"]
    assert opened["place"]() == accelerators.CPU_PLACEMENT
    assert opened["gpu"] == tried  # auto does not try it again
    monkeypatch.setattr(
        "src.backend.common.embeddings_config.load_embedding_policy",
        lambda: SimpleNamespace(
            encoder_device="gpu", gpu_preference="high_performance"
        ),
    )
    opened["gpu_output"] = GOOD
    assert opened["place"]() == GPU  # "gpu" checks again


def test_a_silent_cpu_fallback_is_not_reported_as_a_gpu(opened: dict[str, Any]) -> None:
    opened["actual"] = CPU
    assert opened["place"]() == accelerators.CPU_PLACEMENT


def test_a_gpu_that_cannot_open_falls_back(opened: dict[str, Any]) -> None:
    opened["gpu_raises"] = True
    assert opened["place"]() == accelerators.CPU_PLACEMENT
    assert accelerators.verdict(GPU, "model") is False


def test_a_file_problem_is_not_blamed_on_the_gpu(
    opened: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    def unwritable(path: Path) -> Path:
        raise FileNotFoundError("path longer than Windows allows")

    monkeypatch.setattr(encoders, "_gpu_model_path", unwritable)
    assert opened["place"]() == accelerators.CPU_PLACEMENT
    assert accelerators.verdict(GPU, "model") is None  # tried again next load
    monkeypatch.setattr(encoders, "_gpu_model_path", lambda path: path)
    assert opened["place"]() == GPU


def test_cpu_mode_never_tries_a_gpu(
    opened: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(
        "src.backend.common.embeddings_config.load_embedding_policy",
        lambda: SimpleNamespace(
            encoder_device="cpu", gpu_preference="high_performance"
        ),
    )
    assert opened["place"]() == accelerators.CPU_PLACEMENT
    assert opened["gpu"] == 0


def test_an_embedder_that_fails_on_the_gpu_finishes_on_the_cpu(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    rows = np.ones((1, 1, 2), dtype=np.float32)
    model = encoders.OnnxEmbedder.__new__(encoders.OnnxEmbedder)
    model._session = _Session(DIRECTML, rows, fail=True)
    model.placement = GPU
    model._model_path = tmp_path / "model.onnx"
    monkeypatch.setattr(encoders, "_feeds", lambda *args: {})
    monkeypatch.setattr(encoders, "_session", lambda path: _Session(CPU, rows))
    np.testing.assert_array_equal(model._run_batch([]), rows)
    assert model.placement == accelerators.CPU_PLACEMENT
    assert real_candidates(available=lambda: [DIRECTML]) == []


def test_a_reranker_that_fails_on_the_gpu_finishes_on_the_cpu(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    logits = np.asarray([[2.5]], dtype=np.float32)
    model = encoders.OnnxCrossEncoder.__new__(encoders.OnnxCrossEncoder)
    model._session = _Session(DIRECTML, logits, fail=True)
    model.placement = GPU
    model._model_path = tmp_path / "model.onnx"
    monkeypatch.setattr(encoders, "_feeds", lambda *args: {})
    monkeypatch.setattr(encoders, "_session", lambda path: _Session(CPU, logits))
    np.testing.assert_array_equal(model._run([]), logits)
    assert model.placement == accelerators.CPU_PLACEMENT


def test_a_cpu_failure_is_still_an_error(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    model = encoders.OnnxCrossEncoder.__new__(encoders.OnnxCrossEncoder)
    model._session = _Session(CPU, GOOD, fail=True)
    model.placement = accelerators.CPU_PLACEMENT
    monkeypatch.setattr(encoders, "_feeds", lambda *args: {})
    with pytest.raises(RuntimeError, match="device removed"):
        model._run([])


def test_probe_comparisons() -> None:
    assert encoders._same_vectors(GOOD, GOOD + 1e-6)
    assert not encoders._same_vectors(GOOD, GOOD[::-1])
    assert not encoders._same_vectors(GOOD, np.full_like(GOOD, np.nan))
    scores = np.asarray([3.0, -1.0, 0.5])
    assert encoders._same_scores(scores, scores + 0.01)
    assert not encoders._same_scores(scores, scores + 0.2)
    assert not encoders._same_scores(scores, np.asarray([3.0, 0.6, 0.5]))


# -- the dependency pin --------------------------------------------------------


def test_another_platforms_pin_is_carried_over(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    from scripts import freeze_constraints

    declaration = tmp_path / "pyproject.toml"
    declaration.write_text(
        '[project]\ndependencies = ["numpy>=1", '
        '"nothere>=1; sys_platform == \'nowhere\'", "absent>=1"]',
        encoding="utf-8",
    )
    pins = tmp_path / "constraints.txt"
    pins.write_text("nothere==2.0\nnumpy==0.1\n", encoding="utf-8")
    monkeypatch.setattr(freeze_constraints, "PYPROJECT", declaration)
    monkeypatch.setattr(freeze_constraints, "CONSTRAINTS", pins)
    with pytest.raises(SystemExit, match="absent"):
        freeze_constraints._pins()
    declaration.write_text(
        '[project]\ndependencies = ["numpy>=1", '
        "\"nothere>=1; sys_platform == 'nowhere'\"]",
        encoding="utf-8",
    )
    found = freeze_constraints._pins()
    assert "nothere==2.0" in found
    assert any(pin.startswith("numpy==") and pin != "numpy==0.1" for pin in found)


# -- the Settings readout -----------------------------------------------------


def _models() -> list[str]:
    from src.backend.common.embeddings_config import load_embedding_policy
    from src.backend.retrieval.config import load_rerank_policy

    embedder = encoders.EMBEDDING_SPECS[load_embedding_policy().model]
    reranker = encoders.RERANKER_SPECS[load_rerank_policy().model]
    return [f"{s.repo}@{s.revision}" for s in (embedder, reranker)]


def test_the_readout_reports_gpus_and_where_each_encoder_runs(
    client: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    arc, radeon = Placement(DIRECTML, "Arc 140V"), Placement(DIRECTML, "Radeon 780M")
    monkeypatch.setattr(accelerators, "candidates", lambda **_: [arc, radeon])
    search, rerank = _models()
    accelerators.remember(arc, search, True)
    accelerators.remember(arc, rerank, True)
    accelerators.remember(radeon, search, False, "output differed from the CPU")
    view = client.get("/settings/encoders").json()
    assert view["mode"] == "auto" and not view["gpu_stopped"]
    assert [(g["device"], g["runtime"], g["status"]) for g in view["gpus"]] == [
        ("Arc 140V", "DirectML", "verified"),
        ("Radeon 780M", "DirectML", "failed"),
    ]
    assert view["gpus"][1]["detail"] == "output differed from the CPU"
    # The autouse fake embedder is loaded on the CPU; the reranker is not.
    assert [(e["role"], e["loaded"], e["on_gpu"]) for e in view["encoders"]] == [
        ("search", True, False),
        ("rerank", False, False),
    ]


def test_the_readout_shows_a_live_gpu_and_a_stopped_one(
    client: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    from src.backend.common import provider

    monkeypatch.setattr(provider, "_RERANKER", SimpleNamespace(placement=GPU))
    view = client.get("/settings/encoders").json()
    assert view["encoders"][1] == {
        "role": "rerank",
        "loaded": True,
        "device": "Arc 140V",
        "runtime": "DirectML",
        "on_gpu": True,
    }
    accelerators.gpu_failed()
    assert client.get("/settings/encoders").json()["gpu_stopped"] is True


def test_cpu_mode_lists_no_gpus(client: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    from src.backend.common import embeddings_config

    real = embeddings_config.load_embedding_policy
    monkeypatch.setattr(
        embeddings_config,
        "load_embedding_policy",
        lambda *a, **k: real(*a, **k).model_copy(update={"encoder_device": "cpu"}),
    )
    monkeypatch.setattr(accelerators, "candidates", lambda **_: [GPU])
    view = client.get("/settings/encoders").json()
    assert view["mode"] == "cpu" and view["gpus"] == []
