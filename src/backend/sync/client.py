"""One desktop sync round: push, then pull (phase 7).

The round talks to the hub through a `Transport` (HTTP with the account's
bearer token in the app, the web app's test client in tests), so this
module knows nothing about tokens or the network.

Cloud storage costs money, so the hub can refuse a course's files (413).
The round then keeps that course local-only, records why for the
settings page, and sends the rest: nothing is blocked or deleted.
"""

from __future__ import annotations

import logging
import tempfile
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Protocol
from uuid import UUID

from src.backend import ports
from src.backend.common.db import connection
from src.backend.sync import engine, linking

logger = logging.getLogger(__name__)

MAX_BLOB_BYTES = 512 * 1024 * 1024


class SyncHttpError(RuntimeError):
    def __init__(self, status: int, detail: str) -> None:
        super().__init__(f"{status}: {detail}")
        self.status = status
        self.detail = detail


class Transport(Protocol):
    def post(self, path: str, body: dict[str, Any]) -> dict[str, Any]: ...

    def get(self, path: str, params: dict[str, Any]) -> dict[str, Any]: ...

    def put_bytes(self, path: str, data: bytes) -> None: ...

    def get_bytes(self, path: str) -> bytes: ...


@dataclass
class Report:
    pushed: int = 0
    pulled: int = 0
    local_only: dict[str, str] = field(default_factory=dict)


def sync_round(transport: Transport, *, max_pages: int = 50) -> Report:
    report = Report()
    with connection() as conn:
        if linking.setting(conn, linking.LINKED) is None:
            return report
        device = str(linking.setting(conn, linking.DEVICE))
    _push(transport, device, report, max_pages)
    _pull(transport, device, report, max_pages)
    return report


def _push(transport: Transport, device: str, report: Report, max_pages: int) -> None:
    for _ in range(max_pages):
        with connection() as conn:
            since = int(linking.setting(conn, linking.PUSH_CURSOR, 0))
            courses = set(linking.setting(conn, linking.COURSES, []))
            changes, last = engine.collect_push(conn, since, courses)
        if last == since:
            return
        if changes:
            try:
                result = transport.post(
                    "/sync/push",
                    {
                        "device_id": device,
                        "batch_id": f"{device}:{since}:{last}",
                        "changes": changes,
                    },
                )
            except SyncHttpError as err:
                if err.status != 413:
                    raise
                _keep_local(changes, err.detail, report)
                continue  # the same changes again, without that course
            _upload_blobs(transport, result.get("need_blobs", []))
            report.pushed += len(changes)
        with connection() as conn:
            linking.put(conn, linking.PUSH_CURSOR, last)
            conn.commit()


def _keep_local(changes: list[dict[str, Any]], reason: str, report: Report) -> None:
    """The hub refused a file for storage: keep the courses whose files were
    in the batch local-only, and say why."""
    with connection() as conn:
        refused = {
            str(change["row"]["course_id"])
            for change in changes
            if change["table"] == "sources" and change["op"] == "upsert"
        }
        if not refused:
            raise SyncHttpError(413, reason)
        local_only = dict(linking.setting(conn, linking.LOCAL_ONLY, {}))
        for course in refused:
            linking.set_course(conn, course, False)
            local_only[course] = reason
        linking.put(conn, linking.LOCAL_ONLY, local_only)
        conn.commit()
    report.local_only.update(dict.fromkeys(refused, reason))


def _upload_blobs(transport: Transport, source_ids: list[str]) -> None:
    for source_id in source_ids:
        with connection() as conn:
            row = conn.execute(
                "SELECT course_id, stored_encoding FROM sources WHERE source_id = :s",
                {"s": source_id},
            ).fetchone()
        if row is None:
            continue
        try:
            data = ports.blobs().read(
                UUID(str(row["course_id"])),
                UUID(source_id),
                row["stored_encoding"],
                max_decompressed_bytes=MAX_BLOB_BYTES,
            )
        except FileNotFoundError:
            continue  # not stored here (yet); the index still syncs
        transport.put_bytes(f"/sync/blobs/{source_id}", data)


def _pull(transport: Transport, device: str, report: Report, max_pages: int) -> None:
    for _ in range(max_pages):
        with connection() as conn:
            since = int(linking.setting(conn, linking.PULL_CURSOR, 0))
        page = transport.get("/sync/pull", {"since": since, "device_id": device})
        changes = page.get("changes", [])
        with connection() as conn:
            owner = str(linking.setting(conn, linking.OWNER))
            pushed = int(linking.setting(conn, linking.PUSH_CURSOR, 0))
            pending = engine.pending_clocks(conn, pushed)
            arrived = engine.apply_pull(conn, changes, owner, pending)
            if arrived:
                courses = set(linking.setting(conn, linking.COURSES, [])) | set(arrived)
                linking.put(conn, linking.COURSES, sorted(courses))
            linking.put(conn, linking.PULL_CURSOR, int(page["cursor"]))
            conn.commit()
        report.pulled += len(changes)
        _download_blobs(
            transport,
            [
                str(change["key"][0])
                for change in changes
                if change["table"] == "sources" and change["op"] == "upsert"
            ],
        )
        if not page.get("more"):
            return


def _download_blobs(transport: Transport, source_ids: list[str]) -> None:
    """Files added on another device, stored here once. A file that can't be
    fetched leaves the source answerable (its index synced) but without its
    original to open."""
    for source_id in source_ids:
        with connection() as conn:
            row = conn.execute(
                "SELECT course_id, uri FROM sources WHERE source_id = :s",
                {"s": source_id},
            ).fetchone()
        if row is None or row["uri"] is not None:
            continue
        try:
            data = transport.get_bytes(f"/sync/blobs/{source_id}")
        except SyncHttpError as err:
            logger.info("file for source %s not fetched (%s)", source_id, err.status)
            continue
        with tempfile.NamedTemporaryFile(delete=False) as handle:
            handle.write(data)
            temp = Path(handle.name)
        try:
            uri = ports.blobs().write_from_temp(
                UUID(str(row["course_id"])), UUID(source_id), temp
            )
        finally:
            temp.unlink(missing_ok=True)
        with connection() as conn:
            linked = linking.setting(conn, linking.LINKED)
            conn.execute("BEGIN IMMEDIATE")
            # Device-local columns: not logged, so not echoed to the hub.
            conn.execute(
                "DELETE FROM app_settings WHERE key = :k", {"k": linking.LINKED}
            )
            conn.execute(
                "UPDATE sources SET uri = :uri, stored_encoding = 'identity'"
                " WHERE source_id = :s",
                {"uri": uri, "s": source_id},
            )
            if linked is not None:
                linking.put(conn, linking.LINKED, linked)
            conn.commit()
