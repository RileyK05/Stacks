"""Loading a course's chunk vectors for the graph.

One place decides which vectors count: dimension-consistent with the
configured model and finite. Mismatched vector spaces (a model swap under
the same name) are excluded, never scored — the retrieval seam's guard.
"""

from __future__ import annotations

from typing import Any
from uuid import UUID

import numpy as np
from src.backend.common.db import Connection
from src.backend.common.embeddings_config import load_embedding_policy
from src.backend.common.queries import get

_FILE = "graph"


def valid_vectors(
    rows: list[dict[str, Any]],
    expected_dimension: int | None = None,
) -> tuple[list[dict[str, Any]], np.ndarray]:
    """Keep only vectors in the configured embedding space with valid bytes."""
    if not rows:
        return [], np.zeros((0, 0), np.float32)
    dimension = (
        expected_dimension
        if expected_dimension is not None
        else load_embedding_policy().dimension
    )
    rows = [
        row
        for row in rows
        if int(row["dimension"]) == dimension
        and len(row["embedding"]) == dimension * np.dtype("<f4").itemsize
    ]
    if not rows:
        return [], np.zeros((0, 0), np.float32)
    matrix = np.empty((len(rows), dimension), dtype=np.float32)
    for index, row in enumerate(rows):
        matrix[index] = np.frombuffer(row["embedding"], dtype="<f4")
    norms = np.empty(len(rows), dtype=np.float32)
    with np.errstate(over="ignore", invalid="ignore"):
        for start in range(0, len(rows), 256):
            stop = start + 256
            norms[start:stop] = np.linalg.norm(matrix[start:stop], axis=1)
    valid = np.isfinite(norms) & (norms > 0)
    if not valid.all():
        rows = [row for row, keep in zip(rows, valid, strict=True) if keep]
        matrix = matrix[valid]
        norms = norms[valid]
    matrix /= norms[:, None]
    return rows, matrix


def load_course_vectors(
    conn: Connection, course_id: UUID, model: str
) -> tuple[list[UUID], np.ndarray, list[dict[str, Any]]]:
    """(chunk ids, matrix, kept rows) for one course and model."""
    rows = conn.execute(
        get(_FILE, "course_chunk_vectors"),
        {"course_id": course_id, "model": model},
    ).fetchall()
    kept, matrix = valid_vectors(
        list(rows), expected_dimension=load_embedding_policy().dimension
    )
    ids = [UUID(str(row["chunk_id"])) for row in kept]
    return ids, matrix, kept
