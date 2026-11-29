import time
from pathlib import Path

import numpy as np
import pytest
from src.backend.common import encoders
from tokenizers import Tokenizer
from tokenizers.models import WordLevel
from tokenizers.pre_tokenizers import Whitespace


def test_embedding_batches_group_by_length_and_restore_original_order(monkeypatch):
    tokenizer = Tokenizer(
        WordLevel(
            {"[UNK]": 0, "[PAD]": 1, "a": 2, "b": 3, "c": 4, "d": 5},
            unk_token="[UNK]",
        )
    )
    tokenizer.pre_tokenizer = Whitespace()
    tokenizer.enable_truncation(max_length=4)
    tokenizer.enable_padding(pad_id=1)
    monkeypatch.setattr(encoders, "ensure_files", lambda spec: Path())
    monkeypatch.setattr(encoders, "_session", lambda path: None)
    monkeypatch.setattr(encoders, "_tokenizer", lambda *args: tokenizer)
    model = encoders.OnnxEmbedder(encoders.GRANITE_EMBEDDING_R2)
    padded_ids = []

    def run(rows):
        padded_ids.append([row.ids for row in rows])
        return np.asarray([[[row.ids[0], sum(row.attention_mask)]] for row in rows])

    monkeypatch.setattr(model, "_run_batch", run)
    texts = ["a a a a a", "b", "c c c", "d d", "b"]
    vectors = model.encode(texts, batch_size=2, normalize_embeddings=False)
    assert padded_ids == [[[3], [3]], [[5, 5, 1], [4, 4, 4]], [[2, 2, 2, 2]]]
    np.testing.assert_array_equal(vectors, [[2, 4], [3, 1], [4, 3], [5, 2], [3, 1]])
    assert model.token_count(texts[0]) == 5
    assert model.encode([]).shape == (0, 0)


def test_mean_pooling_ignores_padding_tokens() -> None:
    from types import SimpleNamespace

    model = encoders.OnnxEmbedder.__new__(encoders.OnnxEmbedder)
    model._pooling = "mean"
    rows = np.asarray([[[1.0, 0.0], [3.0, 4.0], [100.0, 100.0]]])
    encodings = [SimpleNamespace(attention_mask=[1, 1, 0])]
    np.testing.assert_allclose(model._pool(rows, encodings), [[2.0, 2.0]])


def test_embedding_deadline_terminates_only_the_timed_out_run(monkeypatch):
    class Session:
        def run(self, outputs, feeds, options):
            if self.blocked:
                deadline = time.monotonic() + 2
                while not options.terminate and time.monotonic() < deadline:
                    time.sleep(0.005)
                assert options.terminate
                raise RuntimeError("terminated by ONNX")
            assert not options.terminate
            return [result]

    result = np.zeros((1, 1), dtype=np.float32)
    model = encoders.OnnxEmbedder.__new__(encoders.OnnxEmbedder)
    session = Session()
    model._session = session
    monkeypatch.setattr(encoders, "_feeds", lambda *args: {})
    monkeypatch.setattr(encoders, "_EMBED_BATCH_TIMEOUT_SECONDS", 0.02)
    session.blocked = True
    with pytest.raises(TimeoutError, match="Creating search embeddings timed out"):
        model._run_batch([])

    session.blocked = False
    monkeypatch.setattr(encoders, "_EMBED_BATCH_TIMEOUT_SECONDS", 2)
    assert model._run_batch([]) is result


def test_reranker_groups_by_length_and_restores_original_scores(monkeypatch):
    tokenizer = Tokenizer(
        WordLevel({"[UNK]": 0, "[PAD]": 1, "a": 2, "b": 3, "q": 4}, unk_token="[UNK]")
    )
    tokenizer.pre_tokenizer = Whitespace()
    tokenizer.enable_padding(pad_id=1)
    batches = []

    class Session:
        def get_inputs(self):
            from types import SimpleNamespace

            return [SimpleNamespace(name="input_ids")]

        def run(self, _outputs, feeds):
            ids = feeds["input_ids"]
            batches.append(ids.shape[1])
            return [np.where(ids == 1, 0, ids).sum(axis=1, keepdims=True)]

    monkeypatch.setattr(encoders, "ensure_files", lambda spec: Path())
    monkeypatch.setattr(encoders, "_session", lambda path: Session())
    monkeypatch.setattr(encoders, "_tokenizer", lambda *args: tokenizer)
    reranker = encoders.OnnxCrossEncoder(encoders.MS_MARCO_MINILM_L6)
    pairs = [("q", text) for text in ("a a a a", "b", "b b b", "a")]
    assert reranker.predict(pairs, batch_size=2) == [12, 7, 13, 6]
    assert batches == [2, 5]


def test_offline_encoder_preload_checks_files_without_downloading(
    monkeypatch, tmp_path
):
    from hashlib import sha256

    from src.backend.runtime import downloads

    payload = b"model"
    spec = encoders.EncoderSpec(
        "repo",
        "rev",
        encoders.RemoteFile("model", sha256(payload).hexdigest(), 5),
        encoders.RemoteFile("tokenizer.json"),
    )

    def download(*args, **kwargs):
        pytest.fail("an offline preload attempted a download")

    monkeypatch.setattr(encoders, "encoder_dir", lambda _: tmp_path)
    monkeypatch.setattr(downloads, "download_verified", download)
    with pytest.raises(FileNotFoundError):
        encoders.ensure_files(spec, allow_download=False)
    model_file = tmp_path / "model"
    model_file.write_bytes(b"wrong")
    with pytest.raises(ValueError, match="checksum mismatch"):
        encoders.ensure_files(spec, allow_download=False)
    model_file.write_bytes(payload)
    (tmp_path / "tokenizer.json").write_text("{}", encoding="utf-8")
    assert encoders.ensure_files(spec, allow_download=False) == tmp_path


def test_cpu_sessions_skip_the_arena_and_prepack_only_when_lean():
    """The arena never shrinks (260 MB measured on granite-r2), so it is
    always off; prepacking doubles the weights' private memory, so a small
    machine keeps them mapped from the file instead."""
    from src.backend.common import encoders

    normal = encoders._options()
    lean = encoders._options(lean=True)
    assert normal.enable_cpu_mem_arena is False
    assert lean.enable_cpu_mem_arena is False
    with pytest.raises(RuntimeError):  # unset: ONNX Runtime prepacks
        normal.get_session_config_entry("session.disable_prepacking")
    assert lean.get_session_config_entry("session.disable_prepacking") == "1"


def test_low_memory_machine_follows_the_configured_threshold(monkeypatch):
    from src.backend.common import encoders
    from src.backend.runtime import hardware

    small = hardware.Hardware("windows", "x64", 8 * hardware.GIB, 4)
    monkeypatch.setattr(hardware, "detect", lambda: small)
    assert encoders.low_memory_machine(8)
    assert not encoders.low_memory_machine(4)
    assert not encoders.low_memory_machine(0)
