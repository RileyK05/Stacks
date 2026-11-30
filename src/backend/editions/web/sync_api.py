"""The hub's sync routes (mounted at /api/sync, phase 7).

A signed-in desktop (bearer token) pushes its changes, pulls the account's
changes from other devices and the web, and moves source files once each.
The engine (`sync/engine.py`) does the checking and applying; this module
adds the account, idempotent batches, storage limits and the files.

Every route acts for the bound actor only. A rejected batch says why in
general terms: it never reveals whether a key exists in another account.
"""

from __future__ import annotations

import hashlib
import json
import tempfile
from pathlib import Path
from typing import Any
from uuid import UUID

from fastapi import APIRouter, HTTPException, Query, Request, Response, status
from pydantic import BaseModel, Field
from src.backend import ports
from src.backend.common.db import connection
from src.backend.common.lifecycle_config import load_lifecycle_policy
from src.backend.editions.web.config import load_auth
from src.backend.editions.web.identity import limit, web_actor
from src.backend.editions.web.metering import StorageLimitError
from src.backend.sync import engine

router = APIRouter(prefix="/sync", tags=["sync"])

MAX_CHANGES = 1000


class PushIn(BaseModel):
    device_id: str = Field(min_length=1, max_length=100)
    batch_id: str = Field(min_length=1, max_length=200)
    changes: list[dict[str, Any]] = Field(max_length=MAX_CHANGES)


class PushResult(BaseModel):
    applied: int
    skipped: int
    renumbered: int
    need_blobs: list[str]


class PullResult(BaseModel):
    changes: list[dict[str, Any]]
    cursor: int
    more: bool


def _rate(request: Request) -> None:
    actor = web_actor(request)
    per_minute = load_auth().rate_limits.proxy_per_minute * 4
    limit(request, "sync", per_minute, str(actor.owner_id))


@router.post("/push", response_model=PushResult)
def push(payload: PushIn, request: Request) -> dict[str, Any]:
    _rate(request)
    owner = str(web_actor(request).owner_id)
    with connection() as conn:
        prior = conn.execute(
            "SELECT result FROM sync_batches WHERE device_id = :d AND batch_id = :b",
            {"d": payload.device_id, "b": payload.batch_id},
        ).fetchone()
        if prior is not None:
            result = prior["result"]
            return json.loads(result) if isinstance(result, str) else dict(result)
        try:
            result = engine.apply_push(conn, owner, payload.device_id, payload.changes)
        except engine.SyncRejectedError as err:
            conn.rollback()
            raise HTTPException(
                status.HTTP_403_FORBIDDEN, f"sync batch rejected: {_public(err)}"
            ) from err
        except StorageLimitError as err:
            conn.rollback()
            raise HTTPException(status.HTTP_413_CONTENT_TOO_LARGE, str(err)) from err
        conn.execute(
            "INSERT INTO sync_batches (device_id, batch_id, result)"
            " VALUES (:d, :b, CAST(:r AS jsonb))",
            {"d": payload.device_id, "b": payload.batch_id, "r": json.dumps(result)},
        )
        conn.commit()
    return result


def _public(err: engine.SyncRejectedError) -> str:
    """Ownership failures read the same whether the row exists elsewhere or
    not at all (rule 6); shape errors say what was wrong."""
    text = str(err)
    if "another account" in text or "doesn't own" in text:
        return "a change touches data this account doesn't own"
    return text


@router.get("/pull", response_model=PullResult)
def pull(
    request: Request,
    since: int = Query(ge=0),
    device_id: str = Query(min_length=1, max_length=100),
) -> dict[str, Any]:
    _rate(request)
    web_actor(request)
    with connection() as conn:
        return engine.collect_pull(conn, since, device_id)


def _source(source_id: UUID) -> dict[str, Any]:
    with connection() as conn:
        row = conn.execute(
            "SELECT course_id, file_hash, uri, stored_encoding, size_bytes"
            " FROM sources WHERE source_id = :s",
            {"s": source_id},
        ).fetchone()
    if row is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "source not found")
    return dict(row)


@router.put("/blobs/{source_id}", status_code=status.HTTP_204_NO_CONTENT)
async def put_blob(source_id: UUID, request: Request) -> Response:
    """A synced source's file, stored once. Its bytes must match the
    source's recorded hash, so a device can't attach other content."""
    _rate(request)
    source = _source(source_id)
    if source["uri"] is not None:
        return Response(status_code=status.HTTP_204_NO_CONTENT)
    maximum = load_lifecycle_policy().max_raw_upload_bytes
    digest = hashlib.sha256()
    size = 0
    with tempfile.NamedTemporaryFile(delete=False) as handle:
        temp = Path(handle.name)
        async for chunk in request.stream():
            size += len(chunk)
            if size > maximum:
                temp.unlink(missing_ok=True)
                raise HTTPException(status.HTTP_413_CONTENT_TOO_LARGE, "file too large")
            digest.update(chunk)
            handle.write(chunk)
    try:
        if source["file_hash"] and digest.hexdigest() != source["file_hash"]:
            raise HTTPException(
                status.HTTP_422_UNPROCESSABLE_CONTENT, "file does not match the source"
            )
        uri = ports.blobs().write_from_temp(
            UUID(str(source["course_id"])), source_id, temp
        )
    finally:
        temp.unlink(missing_ok=True)
    with connection() as conn:
        conn.execute(
            "UPDATE sources SET uri = :u, stored_encoding = 'identity'"
            " WHERE source_id = :s",
            {"u": uri, "s": source_id},
        )
        conn.commit()
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.get("/blobs/{source_id}")
def get_blob(source_id: UUID, request: Request) -> Response:
    _rate(request)
    source = _source(source_id)
    if source["uri"] is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "file not stored")
    data = ports.blobs().read(
        UUID(str(source["course_id"])),
        source_id,
        source["stored_encoding"],
        max_decompressed_bytes=load_lifecycle_policy().max_raw_upload_bytes,
    )
    return Response(
        content=data,
        media_type="application/octet-stream",
        headers={"X-Content-Type-Options": "nosniff"},
    )
