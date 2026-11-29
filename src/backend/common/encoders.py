"""In-process encoders on ONNX Runtime (plan §5.3, Phase 5).

The embedding model and the reranker run as ONNX graphs with Hugging Face
`tokenizers` — no torch, which keeps the desktop build small. Each encoder
is pinned to an exact Hugging Face revision (the download URL names the
commit, so no file can change underneath us) and large files are verified
against their sha256 before use.

`OnnxEmbedder` reproduces the sentence-transformers pipeline the chunk
embeddings were created with (same model, CLS pooling, L2 normalization),
so switching runtimes needs no re-embedding; scripts/check_encoders.py
checks that parity against the torch implementation.
"""

from __future__ import annotations

import functools
import hashlib
import json
import logging
import os
import threading
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from threading import Timer
from typing import Any

import numpy as np
from src.backend.common import accelerators, onnx_graph
from src.backend.common.accelerators import Placement
from src.backend.common.config import get_settings

logger = logging.getLogger(__name__)
_EMBED_BATCH_TIMEOUT_SECONDS = 120


@dataclass(frozen=True)
class RemoteFile:
    path: str  # path inside the repo
    sha256: str | None = None  # LFS files; small files are pinned by revision
    size_bytes: int | None = None


@dataclass(frozen=True)
class EncoderSpec:
    repo: str
    revision: str
    model: RemoteFile
    tokenizer: RemoteFile
    extra: tuple[RemoteFile, ...] = ()
    # The SentenceTransformers repo this ONNX export was converted from.
    # `scripts/check_encoders.py` loads it as the torch reference so the
    # parity check and the shipped ONNX graph cannot name different
    # models (T-21).
    source_repo: str | None = None

    def url(self, file: RemoteFile) -> str:
        return f"https://huggingface.co/{self.repo}/resolve/{self.revision}/{file.path}"

    @property
    def files(self) -> tuple[RemoteFile, ...]:
        return (self.model, self.tokenizer, *self.extra)

    @property
    def torch_repo(self) -> str:
        return self.source_repo or self.repo


def encoder_dir(spec: EncoderSpec) -> Path:
    slug = spec.repo.replace("/", "--")
    return Path(get_settings().data_dir) / "models" / "encoders" / slug / spec.revision


def ensure_files(spec: EncoderSpec, *, allow_download: bool = True) -> Path:
    """Download (once) and verify every file of an encoder; returns its
    directory. Offline after the first run."""
    import httpx
    from src.backend.runtime.downloads import download_verified, sha256_of

    root = encoder_dir(spec)
    for file in spec.files:
        target = root / file.path
        if not allow_download:
            if not target.is_file() or (
                file.size_bytes is not None and target.stat().st_size != file.size_bytes
            ):
                raise FileNotFoundError(target)
            if file.sha256 and sha256_of(target) != file.sha256:
                raise ValueError(f"checksum mismatch for {target.name}")
            continue
        if file.sha256 and file.size_bytes:
            download_verified(
                spec.url(file), target, sha256=file.sha256, size_bytes=file.size_bytes
            )
            continue
        max_bytes = 32 * 1024 * 1024
        if target.is_file() and 0 < target.stat().st_size <= max_bytes:
            continue
        target.parent.mkdir(parents=True, exist_ok=True)
        partial = target.with_name(target.name + ".part")
        try:
            with (
                httpx.stream(
                    "GET", spec.url(file), follow_redirects=True, timeout=60.0
                ) as response,
                partial.open("wb") as handle,
            ):
                response.raise_for_status()
                written = 0
                for block in response.iter_bytes(1 << 20):
                    written += len(block)
                    if written > max_bytes:
                        raise ValueError("encoder metadata exceeds the download limit")
                    handle.write(block)
            partial.replace(target)
        except Exception:
            partial.unlink(missing_ok=True)
            raise
    return root


def encoder_threads(configured: int = 0) -> int:
    """Threads for one ONNX session: the configured count, else half the
    logical cores. On a hyperthreaded CPU that is one per physical core;
    on a hybrid laptop (Intel Core Ultra, Apple M) it is about the
    performance cores. Spreading the work over every core made each step
    wait for the slowest one: 4 threads matched 7 on a 4+4-core laptop with
    40% less CPU time."""
    return configured if configured > 0 else max(1, (os.cpu_count() or 2) // 2)


def low_memory_machine(threshold_gb: float) -> bool:
    """True on a machine with at most `threshold_gb` of RAM (0 = never)."""
    if threshold_gb <= 0:
        return False
    from src.backend.runtime.hardware import detect

    try:
        return detect().ram_gb <= threshold_gb
    except (OSError, ValueError):  # an unreadable probe is not a small machine
        return False


def _options(*, lean: bool = False) -> Any:
    import onnxruntime as ort
    from src.backend.common.embeddings_config import load_embedding_policy

    options = ort.SessionOptions()
    options.intra_op_num_threads = encoder_threads(
        load_embedding_policy().encoder_threads
    )
    options.graph_optimization_level = ort.GraphOptimizationLevel.ORT_ENABLE_ALL
    # No busy-waiting between runs: the embedder and reranker share the cores,
    # and a spinning pool slowed the next model's run (query embedding 60 ->
    # 30 ms) and burned CPU while the app sat idle.
    options.add_session_config_entry("session.intra_op.allow_spinning", "0")
    # The CPU arena grows to the largest batch it has served and never
    # shrinks: granite-r2 held 260 MB more after 96 passages with it, at the
    # same speed without it (measured on CPU; DirectML has its own allocator).
    options.enable_cpu_mem_arena = False
    if lean:
        # Prepacking copies every weight into a matmul-friendly layout, so
        # the model sits in memory twice as private pages. Without it the
        # weights stay mapped from the model file, which Windows can drop
        # under pressure instead of paging out: 500 MB less committed memory
        # for about 20% slower embedding.
        options.add_session_config_entry("session.disable_prepacking", "1")
        # No pre-planned activation buffers either: they kept the largest
        # batch's memory for the life of the app.
        options.enable_mem_pattern = False
    return options


def _session(model_path: Path) -> Any:
    import onnxruntime as ort
    from src.backend.common.embeddings_config import load_embedding_policy

    lean = low_memory_machine(load_embedding_policy().lean_at_or_below_ram_gb)
    return ort.InferenceSession(
        str(model_path), sess_options=_options(lean=lean), providers=[accelerators.CPU]
    )


def _gpu_session(model_path: Path, provider: str, preference: str) -> Any:
    import onnxruntime as ort

    options = _options()
    if provider == accelerators.DIRECTML:
        # DirectML requires both (ONNX Runtime's DirectML notes).
        options.enable_mem_pattern = False
        options.execution_mode = ort.ExecutionMode.ORT_SEQUENTIAL
    return ort.InferenceSession(
        str(model_path),
        sess_options=options,
        providers=[
            (provider, accelerators.provider_options(provider, preference)),
            accelerators.CPU,
        ],
    )


def _gpu_model_path(model_path: Path) -> Path:
    """The graph DirectML can run whole: exact Gelu rewritten as erf
    (onnx_graph). Written once beside the original, so it keeps reading the
    same weights file; the original when there is nothing to rewrite."""
    data = model_path.read_bytes()
    target = model_path.with_name(
        f"{model_path.stem}.gpu-{hashlib.sha256(data).hexdigest()[:12]}.onnx"
    )
    if target.is_file():
        return target
    rewritten, count = onnx_graph.rewrite_exact_gelu(data)
    if not count:
        return model_path
    partial = target.with_name(target.name + ".part")
    partial.write_bytes(rewritten)
    partial.replace(target)
    return target


def _place(
    model_path: Path,
    model: str,
    probe: Callable[[Any], np.ndarray],
    matches: Callable[[np.ndarray, np.ndarray], bool],
) -> tuple[Any, Placement]:
    """Open the encoder on the best device that works (accelerators).

    A GPU is used only when ONNX Runtime really placed the model on it (it
    silently retries on the CPU when a provider fails to start) and, the
    first time, when its probe output matches the CPU's. Anything else falls
    through to the next device and finally the CPU, so an encoder always
    opens."""
    from src.backend.common.embeddings_config import load_embedding_policy

    policy = load_embedding_policy()
    if policy.encoder_device != "cpu":
        for placement in accelerators.candidates(preference=policy.gpu_preference):
            known = accelerators.verdict(placement, model)
            if known is False and policy.encoder_device == "auto":
                continue
            path = model_path
            if placement.provider == accelerators.DIRECTML:
                try:
                    path = _gpu_model_path(model_path)
                except (OSError, ValueError):
                    # Our file could not be written or read (disk full, a
                    # path past Windows' length limit): not the GPU's fault,
                    # so nothing is remembered and the next load tries again.
                    logger.warning(
                        "could not prepare %s for %s; using the CPU this time",
                        model,
                        placement.device,
                        exc_info=True,
                    )
                    continue
            try:
                session = _gpu_session(path, placement.provider, policy.gpu_preference)
                actual = session.get_providers()[0]
                if actual != placement.provider:
                    raise RuntimeError(f"ONNX Runtime fell back to {actual}")
                if known is not True:
                    reference = _session(model_path)
                    expected, got = probe(reference), probe(session)
                    del reference
                    if not matches(expected, got):
                        accelerators.remember(
                            placement, model, False, "output differed from the CPU"
                        )
                        logger.warning(
                            "%s gave different results on %s; using another device",
                            model,
                            placement.device,
                        )
                        continue
                    accelerators.remember(placement, model, True)
                logger.info(
                    "%s runs on %s (%s)", model, placement.device, placement.provider
                )
                return session, placement
            except Exception as err:  # noqa: BLE001 - any GPU failure falls back
                logger.warning(
                    "could not run %s on %s; trying the next device",
                    model,
                    placement.device,
                    exc_info=True,
                )
                accelerators.remember(
                    placement, model, False, f"{type(err).__name__}: {err}"
                )
    return _session(model_path), accelerators.CPU_PLACEMENT


def _probe_run(
    session: Any, encodings: list[Any], padding: dict[str, Any]
) -> np.ndarray:
    width = max(len(encoding) for encoding in encodings)
    for encoding in encodings:
        encoding.pad(width, **padding)
    return np.asarray(session.run(None, _feeds(session, encodings))[0])


def _same_vectors(expected: np.ndarray, got: np.ndarray) -> bool:
    """Every probe vector points the same way (cosine 0.9999 or more)."""
    return (
        expected.shape == got.shape
        and bool(np.isfinite(got).all())
        and float(np.min(np.sum(expected * got, axis=1))) >= 0.9999
    )


def _same_scores(expected: np.ndarray, got: np.ndarray) -> bool:
    """Logits within 0.05 of each other, in the same order."""
    first, second = expected.reshape(-1), got.reshape(-1)
    return (
        first.shape == second.shape
        and bool(np.isfinite(second).all())
        and float(np.max(np.abs(first - second))) <= 0.05
        and list(np.argsort(-first)) == list(np.argsort(-second))
    )


_PROBE_TEXTS = (
    "Carrying capacity limits how far a population can grow.",
    "Week 3",
    "Keystone predators hold grazers in check, so plants recover along the "
    "river and the whole food web shifts. " * 6,
)
# Guards a switch from a failed GPU session to the CPU.
_SWAP_LOCK = threading.Lock()


def _tokenizer(root: Path, spec: EncoderSpec, max_length: int) -> Any:
    from tokenizers import Tokenizer

    tokenizer = Tokenizer.from_file(str(root / spec.tokenizer.path))
    tokenizer.enable_truncation(max_length=max_length)
    pad_token = "[PAD]"
    special = root / "special_tokens_map.json"
    if special.is_file():
        value = json.loads(special.read_text(encoding="utf-8")).get("pad_token")
        pad_token = (
            value["content"] if isinstance(value, dict) else (value or pad_token)
        )
    pad_id = tokenizer.token_to_id(pad_token)
    if pad_id is None:
        logger.warning("pad token %r has no id; padding with id 0", pad_token)
        pad_id = 0
    tokenizer.enable_padding(pad_id=pad_id, pad_token=pad_token)
    return tokenizer


def _feeds(session: Any, encodings: list[Any]) -> dict[str, np.ndarray]:
    available = {inp.name for inp in session.get_inputs()}
    feeds: dict[str, np.ndarray] = {
        "input_ids": np.asarray([e.ids for e in encodings], dtype=np.int64),
        "attention_mask": np.asarray(
            [e.attention_mask for e in encodings], dtype=np.int64
        ),
    }
    if "token_type_ids" in available:
        feeds["token_type_ids"] = np.asarray(
            [e.type_ids for e in encodings], dtype=np.int64
        )
    return {name: value for name, value in feeds.items() if name in available}


class OnnxEmbedder:
    """Sentence embeddings: transformer → CLS or mean pooling → L2-normalize."""

    def __init__(
        self,
        spec: EncoderSpec,
        *,
        max_length: int = 8192,
        root: Path | None = None,
        pooling: str = "cls",
    ) -> None:
        if pooling not in {"cls", "mean"}:
            raise ValueError(f"unknown pooling: {pooling}")
        self._pooling = pooling
        root = root if root is not None else ensure_files(spec)
        self._tokenizer = _tokenizer(root, spec, max_length)
        padding = self._tokenizer.padding
        self._padding = {
            key: padding[key]
            for key in ("direction", "pad_id", "pad_type_id", "pad_token")
        }
        from tokenizers import Tokenizer

        self._count_tokenizer = Tokenizer.from_str(self._tokenizer.to_str())
        self._count_tokenizer.no_truncation()
        self._dimension: int | None = None
        self._model_path = root / spec.model.path
        self._session, self.placement = _place(
            self._model_path, f"{spec.repo}@{spec.revision}", self._probe, _same_vectors
        )
        # Retrieval budgets count the same chunks on every question.
        self._token_counts = functools.lru_cache(maxsize=8192)(self._count_tokens)

    placement: Placement = accelerators.CPU_PLACEMENT

    def _count_tokens(self, text: str) -> int:
        return len(self._count_tokenizer.encode(text).ids)

    def _pool(self, rows: np.ndarray, encodings: list[Any]) -> np.ndarray:
        if getattr(self, "_pooling", "cls") == "mean":
            mask = np.asarray(
                [encoding.attention_mask for encoding in encodings], dtype=np.float32
            )[:, :, None]
            values = (rows * mask).sum(axis=1) / np.maximum(mask.sum(axis=1), 1)
        else:
            values = rows[:, 0, :]
        return np.asarray(values, dtype=np.float32)

    def _probe(self, session: Any) -> np.ndarray:
        texts = list(_PROBE_TEXTS)
        encodings = self._tokenizer.encode_batch(texts)
        rows = _probe_run(session, encodings, self._padding)
        values = self._pool(rows, encodings)
        return np.asarray(values / np.linalg.norm(values, axis=1, keepdims=True))

    def _fall_back(self, err: Exception) -> None:
        with _SWAP_LOCK:
            if not self.placement.on_gpu:
                return
            logger.warning(
                "the search encoder failed on %s (%s); continuing on the CPU",
                self.placement.device,
                err,
            )
            accelerators.gpu_failed()
            self._session = _session(self._model_path)
            self.placement = accelerators.CPU_PLACEMENT

    def token_count(self, text: str) -> int:
        return int(self._token_counts(text))

    def get_embedding_dimension(self) -> int:
        if self._dimension is None:
            self._dimension = int(self.encode(["dimension probe"]).shape[1])
        return self._dimension

    def _run_batch(self, encodings: list[Any]) -> np.ndarray:
        import onnxruntime as ort

        feeds = _feeds(self._session, encodings)
        options = ort.RunOptions()

        def terminate() -> None:
            options.terminate = True

        timer = Timer(_EMBED_BATCH_TIMEOUT_SECONDS, terminate)
        timer.daemon = True
        timer.start()
        try:
            return np.asarray(self._session.run(None, feeds, options)[0])
        except Exception as err:
            if options.terminate:
                raise TimeoutError(
                    "Creating search embeddings timed out. Retry indexing this source."
                ) from err
            if not self.placement.on_gpu:
                raise
            failed = err
        finally:
            timer.cancel()
        # A GPU that fails mid-run (driver reset, out of memory) hands the
        # work to the CPU instead of failing the search or the upload.
        self._fall_back(failed)
        return self._run_batch(encodings)

    def encode(
        self,
        texts: list[str],
        batch_size: int = 4,
        normalize_embeddings: bool = True,
        show_progress_bar: bool = False,
    ) -> np.ndarray:
        del show_progress_bar
        if batch_size < 1:
            raise ValueError("embedding batch size must be positive")
        output: np.ndarray | None = None
        # Batch similar lengths together: the tokenizer pads each call to its
        # longest text, so mixed lengths spend most of the work on padding.
        # The group bound keeps a large source from retaining every encoding
        # while inference runs; output order is restored below.
        group_size = max(128, batch_size)
        for start in range(0, len(texts), group_size):
            group = texts[start : start + group_size]
            order = sorted(range(len(group)), key=lambda index: len(group[index]))
            for offset in range(0, len(order), batch_size):
                indices = order[offset : offset + batch_size]
                encodings = self._tokenizer.encode_batch(
                    [group[index] for index in indices]
                )
                vectors = self._pool(self._run_batch(encodings), encodings)
                if normalize_embeddings:
                    norms = np.linalg.norm(vectors, axis=1, keepdims=True)
                    vectors /= np.maximum(norms, np.float32(1e-12))
                if output is None:
                    output = np.empty((len(texts), vectors.shape[1]), dtype=np.float32)
                output[start + np.asarray(indices)] = vectors
        return output if output is not None else np.zeros((0, 0), np.float32)


class OnnxCrossEncoder:
    """Query–passage relevance scores (the model's single logit)."""

    def __init__(self, spec: EncoderSpec, *, max_length: int = 512) -> None:
        root = ensure_files(spec)
        self._tokenizer = _tokenizer(root, spec, max_length)
        self._padding = {
            key: self._tokenizer.padding[key]
            for key in ("direction", "pad_id", "pad_type_id", "pad_token")
        }
        self._tokenizer.no_padding()
        self._model_path = root / spec.model.path
        self._session, self.placement = _place(
            self._model_path, f"{spec.repo}@{spec.revision}", self._probe, _same_scores
        )

    placement: Placement = accelerators.CPU_PLACEMENT

    def _probe(self, session: Any) -> np.ndarray:
        pairs = [(_PROBE_TEXTS[0], text) for text in _PROBE_TEXTS]
        return _probe_run(session, self._tokenizer.encode_batch(pairs), self._padding)

    def _run(self, batch: list[Any]) -> Any:
        try:
            return self._session.run(None, _feeds(self._session, batch))[0]
        except Exception as err:
            with _SWAP_LOCK:
                if not self.placement.on_gpu:
                    raise
                logger.warning(
                    "the reranker failed on %s (%s); continuing on the CPU",
                    self.placement.device,
                    err,
                )
                accelerators.gpu_failed()
                self._session = _session(self._model_path)
                self.placement = accelerators.CPU_PLACEMENT
            return self._session.run(None, _feeds(self._session, batch))[0]

    def predict(self, pairs: list[tuple[str, str]], batch_size: int = 4) -> list[float]:
        # Small batches: candidates run from under 100 to 512 tokens, and a
        # larger batch pads its short pairs to its longest one. 4 scored a
        # 29-passage pool 20% faster than 16, with identical scores.
        scores = [0.0] * len(pairs)
        group_size = max(128, batch_size)
        for start in range(0, len(pairs), group_size):
            encodings = self._tokenizer.encode_batch(pairs[start : start + group_size])
            order = sorted(range(len(encodings)), key=lambda i: len(encodings[i]))
            for offset in range(0, len(order), batch_size):
                indices = order[offset : offset + batch_size]
                batch = [encodings[index] for index in indices]
                width = len(batch[-1])
                for encoding in batch:
                    encoding.pad(width, **self._padding)
                logits = self._run(batch)
                for index, row in zip(
                    indices, np.asarray(logits).reshape(len(batch), -1), strict=True
                ):
                    scores[start + index] = float(row[0])
        return scores


GRANITE_EMBEDDING_R2 = EncoderSpec(
    repo="onnx-community/granite-embedding-english-r2-ONNX",
    revision="2a49b9c076aa627b14bc528b36b67462808ccc23",
    model=RemoteFile(
        "onnx/model.onnx",
        "ce8cf0b24f01ef35797265b7c392da8fc0a79e532ab6972a82e4c1a90f8466cb",
        324575,
    ),
    tokenizer=RemoteFile("tokenizer.json"),
    extra=(
        RemoteFile(
            "onnx/model.onnx_data",
            "8908e322c264f4ce0618efb5405a2b044541efc8711fa770f56ca9661898cb49",
            604445696,
        ),
        RemoteFile("special_tokens_map.json"),
    ),
    source_repo="ibm-granite/granite-embedding-english-r2",
)

# A small encoder used only to screen paragraph boundaries during indexing.
# It is far cheaper than granite-r2 (a 22M-parameter BERT against a 149M
# embedding model), and a high cosine on its mean-pooled vectors means the
# two sides are so clearly continuous that the full comparison can be
# skipped. A boundary below that bar still gets the full model, so the
# screen can save work but cannot split passages on its own.
MINILM_L6 = EncoderSpec(
    repo="Xenova/all-MiniLM-L6-v2",
    revision="751bff37182d3f1213fa05d7196b954e230abad9",
    model=RemoteFile(
        "onnx/model.onnx",
        "759c3cd2b7fe7e93933ad23c4c9181b7396442a2ed746ec7c1d46192c469c46e",
        90387606,
    ),
    tokenizer=RemoteFile("tokenizer.json"),
    extra=(RemoteFile("special_tokens_map.json"),),
    source_repo="sentence-transformers/all-MiniLM-L6-v2",
)

MS_MARCO_MINILM_L6 = EncoderSpec(
    repo="cross-encoder/ms-marco-MiniLM-L6-v2",
    revision="233902d25c440f23af6f7d6e94d2946bac0bee0a",
    model=RemoteFile(
        "onnx/model.onnx",
        "5d3e70fd0c9ff14b9b5169a51e957b7a9c74897afd0a35ce4bd318150c1d4d4a",
        91011230,
    ),
    tokenizer=RemoteFile("tokenizer.json"),
    extra=(RemoteFile("special_tokens_map.json"),),
)

# Model names as configured (configs/*.toml) → their ONNX builds.
EMBEDDING_SPECS = {"ibm-granite/granite-embedding-english-r2": GRANITE_EMBEDDING_R2}
BOUNDARY_SPECS = {"Xenova/all-MiniLM-L6-v2": MINILM_L6}
RERANKER_SPECS = {"cross-encoder/ms-marco-MiniLM-L6-v2": MS_MARCO_MINILM_L6}
