"""Prepare outside a transaction, then publish one complete source index."""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from functools import lru_cache
from typing import Any
from uuid import UUID, uuid4, uuid5

import numpy as np
from src.backend.common import provider
from src.backend.common.db import Connection
from src.backend.common.embeddings_config import EmbeddingPolicy, load_embedding_policy
from src.backend.common.encoders import EMBEDDING_SPECS
from src.backend.common.queries import get
from src.backend.ingest.extract import ExtractedSource, ExtractionReport
from src.backend.rag.config import PassagePolicy
from src.backend.rag.segment import ContainerSpan, Segmentation, segment, windows

# Bump when extracted text or page coverage changes, so an older index can
# be marked stale.
EXTRACTION_VERSION = "structured-v4"
MAX_REUSED_BOUNDARY_VECTORS = 512
MAX_CACHED_TOKEN_COUNT_CHARS = 4096


def digest(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _embedding_fingerprint(policy: EmbeddingPolicy) -> str | None:
    spec = EMBEDDING_SPECS.get(policy.model)
    if spec is None:
        return None
    return digest(
        json.dumps(
            [
                "cls-l2-f32-v1",
                policy.model,
                policy.dimension,
                policy.document_prefix,
                spec.revision,
                spec.model.sha256,
            ]
        )
    )


@dataclass(frozen=True)
class PreparedIndex:
    source_id: UUID
    course_id: UUID
    file_hash: str
    previous_revision: str | None
    revision: str
    policy: PassagePolicy
    segmentation: Segmentation
    containers: tuple[dict[str, Any], ...]
    locators: tuple[dict[str, Any], ...]
    passages: tuple[dict[str, Any], ...]
    links: tuple[dict[str, Any], ...]
    search_windows: tuple[dict[str, Any], ...]
    embeddings: tuple[dict[str, Any], ...]
    embedding_fingerprint: str | None
    report: ExtractionReport | None = None


def prepare(
    conn: Connection,
    source_id: UUID,
    extracted: ExtractedSource,
    policy: PassagePolicy,
    *,
    structure: tuple[ContainerSpan, ...] | None = None,
) -> PreparedIndex:
    fence = conn.execute(
        get("passages", "source_fence"), {"source_id": source_id}
    ).fetchone()
    if fence is None or fence["deleted_at"] is not None:
        raise ValueError("source is no longer available")
    if not extracted.text.strip():
        raise ValueError("source contains no searchable text")
    if conn.in_transaction:
        raise RuntimeError("index preparation cannot hold a write transaction")
    text = extracted.text
    text_hash = digest(text)
    revision = str(uuid4())
    cached_count = lru_cache(maxsize=512)(provider.embedding_token_count)

    def count(value: str) -> int:
        if len(value) > MAX_CACHED_TOKEN_COUNT_CHARS:
            return provider.embedding_token_count(value)
        return cached_count(value)

    boundary_vectors: dict[str, np.ndarray] = {}

    def encode_boundaries(texts: list[str]) -> np.ndarray:
        unique = list(dict.fromkeys(texts))
        values = np.asarray(provider.embed_chunks(unique), dtype=np.float32)
        vectors = dict(zip(unique, values, strict=True))
        # Short blocks often appear unchanged in the search windows. Keep
        # a bounded cache across the two passes, scoped to this source.
        # Segmentation asks for a boundary or two at a time, so the bound
        # is on the cache's total size, not on one call.
        if (
            len(boundary_vectors) + len(vectors) <= MAX_REUSED_BOUNDARY_VECTORS
            and values.ndim == 2
            and np.isfinite(values).all()
            and (np.linalg.norm(values, axis=1) > 0).all()
        ):
            boundary_vectors.update(vectors)
        return np.asarray([vectors[text] for text in texts])

    screen = None
    if load_embedding_policy().boundary_enabled:

        def screen_encoder(values: list[str]) -> np.ndarray:
            return provider.embed_boundary_texts(values)

        screen = screen_encoder

    segmentation = segment(
        text,
        policy,
        encode=encode_boundaries,
        screen=screen,
        token_count=count,
        structure=structure,
        page_breaks=tuple(
            loc.start
            for loc in extracted.locators
            if loc.locator_type in {"page", "slide", "sheet"}
        ),
    )
    root_id = uuid5(source_id, f"{text_hash}:document")
    container_ids = [
        uuid5(source_id, f"{text_hash}:container:{c.start}:{c.level}")
        for c in segmentation.containers
    ]
    container_rows = [
        {
            "container_id": root_id,
            "source_id": source_id,
            "revision": revision,
            "parent_id": None,
            "title": "Document",
            "level": 0,
            "origin": "source",
            "char_start": 0,
            "char_end": len(text),
        }
    ]
    for i, container in enumerate(segmentation.containers):
        container_rows.append(
            {
                "container_id": container_ids[i],
                "source_id": source_id,
                "revision": revision,
                "parent_id": container_ids[container.parent_index]
                if container.parent_index is not None
                else root_id,
                "title": container.title,
                "level": container.level,
                "origin": container.origin,
                "char_start": container.start,
                "char_end": container.end,
            }
        )
    locator_rows = [
        {
            "locator_id": span.locator_id,
            "source_id": source_id,
            "locator_type": span.locator_type,
            "start": str(span.start),
            "end_value": str(span.end),
            "label": span.label,
            "description": span.description,
        }
        for span in extracted.locators
    ]
    # Reuse an existing identity when the exact source span is unchanged.
    previous = conn.execute(
        get("passages", "previous_passages"), {"source_id": source_id}
    ).fetchall()
    existing: dict[tuple[int, int, str], UUID] = {}
    cursor = 0
    for row in previous:
        start = row["char_start"]
        if start is None:
            start = text.find(row["text"], cursor)
        if start >= 0:
            end = start + len(row["text"])
            existing[(start, end, row["text"])] = row["chunk_id"]
            cursor = end
    passage_rows: list[dict[str, Any]] = []
    links: list[dict[str, Any]] = []
    search_rows: list[dict[str, Any]] = []
    window_texts: list[str] = []
    for span in segmentation.passages:
        passage_text = text[span.start : span.end]
        if not passage_text.strip():
            continue
        index = len(passage_rows)
        chunk_id = existing.get((span.start, span.end, passage_text)) or uuid5(
            source_id, f"{text_hash}:passage:{span.start}:{span.end}"
        )
        locations = [
            loc.locator_id
            for loc in extracted.locators
            if loc.start < span.end and loc.end > span.start
        ]
        if not locations:
            raise ValueError(f"passage {index} has no source location")
        passage_rows.append(
            {
                "chunk_id": chunk_id,
                "source_id": source_id,
                "locator_id": locations[0],
                "chunk_index": index,
                "text": passage_text,
                "revision": revision,
                "container_id": container_ids[span.container_index]
                if span.container_index is not None
                else root_id,
                "char_start": span.start,
                "char_end": span.end,
                "unit_kind": span.kind,
                "boundary": span.boundary,
            }
        )
        links.extend(
            {"chunk_id": chunk_id, "locator_id": location} for location in locations
        )
        for start, end in windows(
            passage_text,
            policy.search_window_tokens,
            policy.window_overlap_tokens,
            token_count=count,
        ):
            value = passage_text[start:end]
            window_texts.append(value)
            search_rows.append(
                {
                    "window_id": uuid5(chunk_id, f"window:{start}:{end}"),
                    "chunk_id": chunk_id,
                    "char_start": start,
                    "char_end": end,
                    "text_hash": digest(value),
                }
            )
    embedding_policy = load_embedding_policy()
    fingerprint = _embedding_fingerprint(embedding_policy)
    unique_windows = {
        row["text_hash"]: value
        for row, value in zip(search_rows, window_texts, strict=True)
    }
    encoded: dict[str, bytes] = {}
    if fingerprint is not None and fingerprint == fence["embedding_fingerprint"]:
        for row in conn.execute(
            get("passages", "previous_window_vectors"),
            {
                "source_id": source_id,
                "revision": fence["revision"],
                "model": embedding_policy.model,
                "dimension": embedding_policy.dimension,
            },
        ):
            key = row["text_hash"]
            blob = row["embedding"]
            if (
                key not in unique_windows
                or key in encoded
                or len(blob) != embedding_policy.dimension * 4
            ):
                continue
            vector = np.frombuffer(blob, dtype="<f4")
            if np.isfinite(vector).all() and np.isclose(np.linalg.norm(vector), 1.0):
                encoded[key] = blob
    pending = {
        key: value for key, value in unique_windows.items() if key not in encoded
    }
    missing = [value for value in pending.values() if value not in boundary_vectors]
    if missing:
        boundary_vectors.update(
            zip(missing, provider.embed_chunks(missing), strict=True)
        )
    if pending:
        vectors = np.asarray(
            [boundary_vectors[value] for value in pending.values()], dtype=np.float32
        )
        expected = (len(pending), embedding_policy.dimension)
        if vectors.shape != expected or not np.isfinite(vectors).all():
            raise ValueError("invalid search-window embeddings")
        norms = np.linalg.norm(vectors, axis=1)
        if not np.isfinite(norms).all() or (norms <= 0).any():
            raise ValueError("empty search-window embeddings")
        vectors /= norms[:, None]
        encoded.update(
            zip(
                pending,
                (v.tobytes() for v in vectors.astype("<f4", copy=False)),
                strict=True,
            )
        )
    grouped: dict[UUID, list[np.ndarray]] = {}
    for row in search_rows:
        blob = encoded[row["text_hash"]]
        row.update(
            model=embedding_policy.model,
            dimension=embedding_policy.dimension,
            embedding=blob,
        )
        grouped.setdefault(row["chunk_id"], []).append(np.frombuffer(blob, dtype="<f4"))
    embeddings = []
    for chunk_id, values in grouped.items():
        representative = np.mean(values, axis=0)
        norm = float(np.linalg.norm(representative))
        if norm <= 0:
            representative = values[0]
        else:
            representative /= norm
        embeddings.append(
            {
                "chunk_id": chunk_id,
                "model": embedding_policy.model,
                "dimension": embedding_policy.dimension,
                "embedding": representative.astype("<f4").tobytes(),
            }
        )
    return PreparedIndex(
        source_id,
        fence["course_id"],
        fence["file_hash"],
        fence["revision"],
        revision,
        policy,
        segmentation,
        tuple(container_rows),
        tuple(locator_rows),
        tuple(passage_rows),
        tuple(links),
        tuple(search_rows),
        tuple(embeddings),
        fingerprint,
        report=extracted.report,
    )


def publish(conn: Connection, prepared: PreparedIndex) -> None:
    """The caller commits only after every derived row has been installed."""
    if conn.in_transaction:
        raise RuntimeError("index publication requires a fresh transaction")
    conn.execute("BEGIN IMMEDIATE")
    params = {"source_id": prepared.source_id, "course_id": prepared.course_id}
    fence = conn.execute(get("passages", "source_fence"), params).fetchone()
    if (
        fence is None
        or fence["deleted_at"] is not None
        or fence["file_hash"] != prepared.file_hash
        or fence["revision"] != prepared.previous_revision
    ):
        raise ValueError("source changed while its index was being prepared")
    conn.execute(get("sources", "snapshot_citations_before_reindex"), params)
    conn.execute(get("ingestion", "delete_chunks"), params)
    conn.execute(get("passages", "delete_containers"), params)
    conn.execute(get("ingestion", "delete_locators"), params)
    conn.executemany(get("passages", "insert_container"), prepared.containers)
    conn.executemany(get("ingestion", "insert_locator"), prepared.locators)
    conn.executemany(get("passages", "insert_passage"), prepared.passages)
    conn.executemany(get("ingestion", "insert_chunk_locator"), prepared.links)
    conn.executemany(get("passages", "insert_window"), prepared.search_windows)
    conn.executemany(get("ingestion", "replace_chunk_embedding"), prepared.embeddings)
    report = prepared.report
    conn.execute(
        get("passages", "publish_index"),
        {
            **params,
            "revision": prepared.revision,
            "file_hash": prepared.file_hash,
            "extraction_version": EXTRACTION_VERSION,
            "segmentation_version": prepared.policy.version,
            "semantic_used": int(prepared.segmentation.semantic_used),
            "warning": prepared.segmentation.warning,
            "pages_total": None if report is None else report.pages_total,
            "pages_empty": None if report is None else report.pages_empty,
            "pages_low_quality": None if report is None else report.pages_low_quality,
            "pages_ocr": None if report is None else report.pages_ocr,
            "embedding_fingerprint": prepared.embedding_fingerprint,
        },
    )
