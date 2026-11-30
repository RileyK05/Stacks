from __future__ import annotations

import sqlite3
from contextlib import suppress
from dataclasses import dataclass
from pathlib import Path
from typing import Any, BinaryIO
from uuid import UUID, uuid4

from src.backend import ports
from src.backend.common import source_weeks, storage, syllabus_sync
from src.backend.common.db import Connection, connection
from src.backend.common.lifecycle_config import load_lifecycle_policy
from src.backend.common.queries import get
from src.backend.common.schemas.base import SourceStatus, SourceType
from src.backend.common.schemas.source_content import Source
from src.backend.ingest import runs as _ingest_runs
from src.backend.ingest.source_kind import sniff_source_type
from src.backend.rag.config import load_policy
from src.backend.rag.store import EXTRACTION_VERSION

_FILE = "sources"


class UnknownCourseError(RuntimeError):
    pass


class DuplicateSourceError(RuntimeError):
    def __init__(self, source_id: UUID) -> None:
        self.source_id = source_id
        super().__init__(f"source content already exists: {source_id}")


@dataclass(frozen=True)
class StoredSource:
    source_id: UUID
    course_id: UUID
    filename: str
    mime_type: str
    source_type: SourceType
    status: SourceStatus
    file_hash: str
    raw_size_bytes: int
    stored_size_bytes: int
    stored_encoding: str


def _stored_source(row: dict[str, Any], raw_size_bytes: int) -> StoredSource:
    return StoredSource(
        source_id=row["source_id"],
        course_id=row["course_id"],
        filename=row["filename"],
        mime_type=row["mime_type"],
        source_type=SourceType(row["source_type"]),
        status=SourceStatus(row["status"]),
        file_hash=row["file_hash"],
        raw_size_bytes=raw_size_bytes,
        stored_size_bytes=int(row["size_bytes"]),
        stored_encoding=row["stored_encoding"],
    )


def upload_source(
    course_id: UUID,
    *,
    filename: str,
    mime_type: str,
    source_type: SourceType | None,
    stream: BinaryIO,
) -> StoredSource:
    """Stream the upload to disk (hashing as it goes), store it, insert
    the row, and enqueue ingestion. The file write happens before the row
    commits; on any failure the file is removed, and a crash in between
    leaves only an orphan the maintenance sweep collects."""
    temp_path, file_hash, raw_size = storage.stream_to_temp(
        stream, max_bytes=load_lifecycle_policy().max_raw_upload_bytes
    )
    stored_temp: Path = temp_path
    source_id = uuid4()
    final_written = False
    try:
        with connection() as conn:
            if (
                conn.execute(
                    get(_FILE, "active_course_exists"), {"course_id": course_id}
                ).fetchone()
                is None
            ):
                raise UnknownCourseError("course not found")
            duplicate = conn.execute(
                get(_FILE, "find_by_hash"),
                {"course_id": course_id, "file_hash": file_hash},
            ).fetchone()
            if duplicate is not None:
                raise DuplicateSourceError(duplicate["source_id"])
            if source_type is None:
                source_type = sniff_source_type(temp_path, filename, mime_type)
            stored_temp, stored_encoding, stored_size = (
                storage.compress_temp_for_storage(temp_path, mime_type)
            )
            # Cloud storage is metered by what is stored (decision 004); the
            # desktop's own disk never is.
            ports.costs().check_storage(course_id=course_id, incoming_bytes=stored_size)
            final_uri = ports.blobs().write_from_temp(course_id, source_id, stored_temp)
            final_written = True
            try:
                row = conn.execute(
                    get(_FILE, "insert_source"),
                    {
                        "source_id": source_id,
                        "course_id": course_id,
                        "filename": storage.sanitize_display_name(filename),
                        "mime_type": mime_type,
                        "source_type": source_type.value,
                        "uri": final_uri,
                        "file_hash": file_hash,
                        "size_bytes": stored_size,
                        "stored_encoding": stored_encoding,
                    },
                ).fetchone()
            except sqlite3.IntegrityError:
                # A concurrent upload of the same bytes won the unique
                # (course_id, file_hash) index between our check and insert.
                conn.rollback()
                duplicate = conn.execute(
                    get(_FILE, "find_by_hash"),
                    {"course_id": course_id, "file_hash": file_hash},
                ).fetchone()
                if duplicate is None:
                    raise
                raise DuplicateSourceError(duplicate["source_id"]) from None
            assert row is not None
            _ingest_runs.enqueue_pending(
                conn, source_id, course_id, "uploaded_new_source"
            )
            conn.commit()
        return _stored_source(row, raw_size)
    except BaseException:
        storage.discard_temp(temp_path)
        storage.discard_temp(stored_temp)
        if final_written:
            with suppress(OSError):
                ports.blobs().remove(course_id, source_id)
        raise


def _index_stale(row: dict[str, Any], segmentation_version: str) -> bool:
    if not row.get("has_index"):
        return False
    return (
        row.get("extraction_version") != EXTRACTION_VERSION
        or row.get("segmentation_version") != segmentation_version
    )


def _to_source(
    row: dict[str, Any],
    segmentation_version: str,
    placed: source_weeks.SourceWeeks = source_weeks.NO_WEEKS,
) -> Source:
    return Source(
        source_id=row["source_id"],
        course_id=row["course_id"],
        filename=row["filename"],
        mime_type=row["mime_type"],
        source_type=row["source_type"],
        status=row["status"],
        size_bytes=row["size_bytes"],
        has_index=bool(row.get("has_index", False)),
        file_hash=row["file_hash"],
        error_message=row["error_message"],
        warning=row.get("warning"),
        pages_total=row.get("pages_total"),
        pages_empty=row.get("pages_empty"),
        pages_low_quality=row.get("pages_low_quality"),
        pages_ocr=row.get("pages_ocr"),
        chunk_count=int(row.get("chunk_count") or 0),
        ingestion_stage=row.get("ingestion_stage"),
        index_stale=_index_stale(row, segmentation_version),
        weeks=list(placed.weeks),
        week_origin=placed.origin,
        created_at=row["created_at"],
    )


def list_sources(course_id: UUID) -> list[Source]:
    segmentation_version = load_policy().version
    with connection() as conn:
        rows = conn.execute(
            get(_FILE, "list_sources"), {"course_id": course_id}
        ).fetchall()
        weeks = source_weeks.course_weeks(conn, course_id)
    unplaced = source_weeks.NO_WEEKS
    return [
        _to_source(row, segmentation_version, weeks.get(row["source_id"], unplaced))
        for row in rows
    ]


def get_source(course_id: UUID, source_id: UUID) -> Source | None:
    with connection() as conn:
        row = conn.execute(
            get(_FILE, "get_source"),
            {"course_id": course_id, "source_id": source_id},
        ).fetchone()
        if row is None:
            return None
        placed = source_weeks.course_weeks(conn, course_id).get(
            source_id, source_weeks.NO_WEEKS
        )
    return _to_source(row, load_policy().version, placed)


def set_source_weeks(
    course_id: UUID, source_id: UUID, weeks: list[int] | None
) -> Source | None:
    """Set a source's weeks by hand (None returns it to inference, [] says
    it has no week). None when the source is not in the course."""
    with connection() as conn:
        row = conn.execute(
            get(_FILE, "get_source"),
            {"course_id": course_id, "source_id": source_id},
        ).fetchone()
        if row is None:
            return None
        source_weeks.set_user_weeks(conn, source_id, weeks)
        conn.commit()
    return get_source(course_id, source_id)


def set_source_type(
    course_id: UUID, source_id: UUID, source_type: SourceType
) -> Source | None:
    with connection() as conn:
        changed = conn.execute(
            get(_FILE, "set_source_type"),
            {
                "course_id": course_id,
                "source_id": source_id,
                "source_type": source_type.value,
            },
        ).fetchone()
        if changed is None:
            conn.rollback()
            return None
        row = conn.execute(
            get(_FILE, "get_source"),
            {"course_id": course_id, "source_id": source_id},
        ).fetchone()
        conn.commit()
    if row is None:
        return None
    # A file can become, or stop being, the syllabus the outline is read from.
    syllabus_sync.refresh_safely(course_id)
    return get_source(course_id, source_id)


def reindex_source(course_id: UUID, source_id: UUID) -> bool:
    """Queue fresh extraction while keeping every existing citation readable."""
    with connection() as conn:
        params = {"course_id": course_id, "source_id": source_id}
        row = conn.execute(get(_FILE, "get_source"), params).fetchone()
        if row is None or row["status"] != "indexed":
            return False
        conn.execute(get(_FILE, "snapshot_citations_before_reindex"), params)
        changed = conn.execute(get(_FILE, "mark_for_reindex"), params)
        if changed.rowcount != 1:
            conn.rollback()
            return False
        conn.execute(get(_FILE, "enqueue_reindex"), params)
        conn.commit()
    return True


def delete_source(course_id: UUID, source_id: UUID) -> bool:
    """Remove one source: its rows cascade, chats stop being narrowed to it,
    then its stored file goes."""
    with connection() as conn:
        row = conn.execute(
            get(_FILE, "delete_source"),
            {"course_id": course_id, "source_id": source_id},
        ).fetchone()
        if row is not None:
            conn.execute(
                get(_FILE, "prune_source_from_chats"),
                {"course_id": course_id, "source_id": source_id},
            )
        conn.commit()
    if row is None:
        return False
    syllabus_sync.refresh_safely(course_id)
    with suppress(OSError):
        ports.blobs().remove(course_id, source_id)
    return True


def requeue_failed(conn: Connection, source_id: UUID, course_id: UUID) -> bool:
    """The deliberate retry path: failed → uploaded + re-enqueued. Returns
    False when the source is not in a failed state (or not in this
    course)."""
    if (
        conn.execute(
            get(_FILE, "get_source"), {"course_id": course_id, "source_id": source_id}
        ).fetchone()
        is None
    ):
        return False
    return _ingest_runs.requeue_failed_source(conn, source_id, course_id)
