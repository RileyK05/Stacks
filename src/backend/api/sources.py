from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from datetime import datetime
from typing import Annotated, Literal
from uuid import UUID

from fastapi import (
    APIRouter,
    File,
    Form,
    HTTPException,
    Query,
    Response,
    UploadFile,
    status,
)
from pydantic import BaseModel, Field
from src.backend.api.deps import require_course
from src.backend.common import sources_repo, storage
from src.backend.common.db import connection
from src.backend.common.lifecycle_config import load_lifecycle_policy
from src.backend.common.queries import get
from src.backend.common.schemas.base import SourceStatus, SourceType
from src.backend.common.source_weeks import MAX_WEEK
from src.backend.ingest import worker as worker_module
from src.backend.ingest.extract import (
    INGESTABLE_MIME_TYPES,
    PDFIUM_LOCK,
    SUPPORTED_FILES_HINT,
    EmptyExtractionError,
    open_pdf,
    png_bytes,
    render_pdf_page,
    resolve_mime_type,
    viewer_text,
)
from src.backend.ingest.office import OfficeFileError

router = APIRouter(prefix="/courses", tags=["sources"])


@contextmanager
def _source_read() -> Iterator[None]:
    try:
        yield
    except FileNotFoundError as err:
        raise HTTPException(
            410, "The stored source file is missing. Upload it again."
        ) from err
    except storage.DecompressionLimitExceededError as err:
        raise HTTPException(
            413, "The stored source exceeds the reader's size limit."
        ) from err
    except (OfficeFileError, EmptyExtractionError, ValueError) as err:
        raise HTTPException(422, f"The stored source could not be read: {err}") from err
    except OSError as err:
        raise HTTPException(
            409, "The stored source file is unavailable. Check file access and retry."
        ) from err


class SourceUploadView(BaseModel):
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


class SourceView(BaseModel):
    """One row of the course's file browser."""

    source_id: UUID
    filename: str
    mime_type: str
    source_type: SourceType
    status: SourceStatus
    has_index: bool = False
    error_message: str | None
    warning: str | None = None
    size_bytes: int | None
    pages_total: int | None = None
    pages_empty: int | None = None
    pages_low_quality: int | None = None
    pages_ocr: int | None = None
    chunk_count: int = 0
    ingestion_stage: str | None = None
    index_stale: bool = False
    weeks: list[int] = Field(default_factory=list)
    # Where `weeks` came from: "user" (set here), "filename" (named in the
    # file's name) or "syllabus" (matched from the course outline).
    week_origin: Literal["user", "canvas", "filename", "syllabus"] | None = None
    created_at: datetime


class SourceTypeUpdate(BaseModel):
    source_type: SourceType


class SourceWeeksUpdate(BaseModel):
    """`weeks` replaces every inferred week; [] says the source has no
    week; null clears the hand-set weeks so inference applies again."""

    weeks: list[Annotated[int, Field(ge=1, le=MAX_WEEK)]] | None = Field(
        max_length=MAX_WEEK
    )


class PassageView(BaseModel):
    text: str
    locator_type: str
    label: str
    description: str | None
    char_start: int = 0
    char_end: int = 0
    text_length: int = 0
    next_start: int | None = None


@router.post(
    "/{course_id}/sources",
    response_model=SourceUploadView,
    status_code=status.HTTP_201_CREATED,
)
def upload_source(
    course_id: UUID,
    file: Annotated[UploadFile, File()],
    source_type: Annotated[SourceType | None, Form()] = None,
) -> SourceUploadView:
    declared = resolve_mime_type(file.filename or "", file.content_type)
    if declared not in INGESTABLE_MIME_TYPES:
        # Reject BEFORE storage: an un-ingestable upload would otherwise
        # take disk space the user can only reclaim by deleting it.
        raise HTTPException(
            status.HTTP_415_UNSUPPORTED_MEDIA_TYPE,
            f"unsupported file type: {file.filename or declared} ({declared}). "
            f"{SUPPORTED_FILES_HINT}",
        )
    try:
        result = sources_repo.upload_source(
            course_id,
            filename=file.filename or "upload",
            mime_type=declared,
            source_type=source_type,
            stream=file.file,
        )
    except sources_repo.UnknownCourseError as err:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "course not found") from err
    except sources_repo.DuplicateSourceError as err:
        raise HTTPException(
            status.HTTP_409_CONFLICT,
            f"source content already uploaded as {err.source_id}",
        ) from err
    except storage.EmptyUploadError as err:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, str(err)) from err
    except storage.RawUploadLimitExceededError as err:
        raise HTTPException(status.HTTP_413_CONTENT_TOO_LARGE, str(err)) from err
    finally:
        file.file.close()
    # Wake the ingestion worker so upload-to-ingestion latency is seconds,
    # not the poll interval.
    worker_module.wakeup()
    return SourceUploadView.model_validate(result, from_attributes=True)


@router.patch("/{course_id}/sources/{source_id}", response_model=SourceView)
def update_source_type(
    course_id: UUID, source_id: UUID, payload: SourceTypeUpdate
) -> SourceView:
    """Change only the label used in passage headers. The file is not reindexed."""
    require_course(course_id)
    updated = sources_repo.set_source_type(course_id, source_id, payload.source_type)
    if updated is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "source not found")
    return SourceView.model_validate(updated, from_attributes=True)


@router.put("/{course_id}/sources/{source_id}/weeks", response_model=SourceView)
def update_source_weeks(
    course_id: UUID, source_id: UUID, payload: SourceWeeksUpdate
) -> SourceView:
    """Place a source in course weeks by hand. Week filters in questions
    ("quiz on Week 3") read these before the filename or the syllabus."""
    require_course(course_id)
    updated = sources_repo.set_source_weeks(course_id, source_id, payload.weeks)
    if updated is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "source not found")
    return SourceView.model_validate(updated, from_attributes=True)


@router.get("/{course_id}/sources", response_model=list[SourceView])
def list_sources(course_id: UUID) -> list[SourceView]:
    """The course's files with their live status, including why a failed
    one failed (review catch #6: a failed upload must never be silent)."""
    require_course(course_id)
    return [
        SourceView.model_validate(source, from_attributes=True)
        for source in sources_repo.list_sources(course_id)
    ]


@router.get("/{course_id}/sources/{source_id}/content")
def source_content(course_id: UUID, source_id: UUID) -> Response:
    """Original source bytes for the in-app viewer, scoped to this course."""
    require_course(course_id)
    with connection() as conn:
        row = conn.execute(
            get("sources", "viewer_source"),
            {"course_id": course_id, "source_id": source_id},
        ).fetchone()
    if row is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "source not found")
    with _source_read():
        readable = viewer_text(
            course_id, source_id, row["mime_type"], row["stored_encoding"]
        )
    if readable is not None:
        # An Office file's bytes are a zip, not something the viewer can
        # show; it gets the text ingestion read, which is what citations
        # point into.
        return Response(
            content=readable.encode("utf-8"),
            media_type="text/plain; charset=utf-8",
            headers={
                "X-Content-Type-Options": "nosniff",
                "Cache-Control": "private, no-store",
            },
        )
    with _source_read():
        data = storage.read_stored(
            course_id,
            source_id,
            row["stored_encoding"],
            max_decompressed_bytes=load_lifecycle_policy().max_decompressed_bytes,
        )
    return Response(
        content=data,
        media_type=row["mime_type"],
        headers={
            "X-Content-Type-Options": "nosniff",
            "Cache-Control": "private, no-store",
        },
    )


@router.get("/{course_id}/sources/{source_id}/pages/{page_number}")
def source_pdf_page(course_id: UUID, source_id: UUID, page_number: int) -> Response:
    """Render one original PDF page for the cited-passage viewer."""
    import pypdfium2 as pdfium

    require_course(course_id)
    with connection() as conn:
        row = conn.execute(
            get("sources", "viewer_source"),
            {"course_id": course_id, "source_id": source_id},
        ).fetchone()
    if row is None or row["mime_type"] != "application/pdf":
        raise HTTPException(status.HTTP_404_NOT_FOUND, "PDF source not found")
    # pdfium is not thread-safe, including PdfDocument() itself (see
    # PDFIUM_LOCK). Opening the file before taking the lock races the
    # ingestion worker, which extracts and rasterizes on its own thread.
    # The PNG encode runs after the lock is released (R6-NEW-m).
    with (
        _source_read(),
        open_pdf(course_id, source_id, row["stored_encoding"]) as stream,
        PDFIUM_LOCK,
    ):
        try:
            pdf = pdfium.PdfDocument(stream)
        except pdfium.PdfiumError as err:
            raise HTTPException(
                422, "The stored PDF could not be opened. Upload a readable copy."
            ) from err
        try:
            page_count = len(pdf)
            if page_number < 1 or page_number > page_count:
                raise HTTPException(status.HTTP_404_NOT_FOUND, "page not found")
            image = render_pdf_page(
                pdf,
                page_number - 1,
                lambda width, height: min(
                    1.5, 4096 / max(width, 1), 4096 / max(height, 1)
                ),
            )
        except pdfium.PdfiumError as err:
            raise HTTPException(422, "This PDF page could not be rendered.") from err
        finally:
            pdf.close()
    payload = png_bytes(image)
    return Response(
        content=payload,
        media_type="image/png",
        headers={
            "X-Page-Count": str(page_count),
            "X-Content-Type-Options": "nosniff",
            "Cache-Control": "private, no-store",
        },
    )


@router.get(
    "/{course_id}/sources/{source_id}/chunks/{chunk_id}",
    response_model=PassageView,
)
def source_passage(
    course_id: UUID,
    source_id: UUID,
    chunk_id: UUID,
    start: Annotated[int, Query(ge=0)] = 0,
    max_chars: Annotated[int | None, Query(ge=1, le=32000)] = None,
) -> PassageView:
    require_course(course_id)
    with connection() as conn:
        row = conn.execute(
            get("sources", "viewer_passage"),
            {"course_id": course_id, "source_id": source_id, "chunk_id": chunk_id},
        ).fetchone()
    if row is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "passage not found")
    view = PassageView.model_validate(row)
    length = len(view.text)
    if start > length:
        raise HTTPException(
            status.HTTP_400_BAD_REQUEST, "passage offset is past its end"
        )
    end = min(length, start + max_chars) if max_chars else length
    return view.model_copy(
        update={
            "text": view.text[start:end],
            "char_start": start,
            "char_end": end,
            "text_length": length,
            "next_start": end if end < length else None,
        }
    )


@router.post("/{course_id}/sources/{source_id}/requeue")
def requeue_source(course_id: UUID, source_id: UUID) -> dict[str, str]:
    """Retry a failed source: failed → uploaded + re-enqueued. 409 when the
    source is not in a failed state."""
    require_course(course_id)
    with connection() as conn:
        requeued = sources_repo.requeue_failed(conn, source_id, course_id)
        conn.commit()
    if not requeued:
        raise HTTPException(status.HTTP_409_CONFLICT, "source is not in a failed state")
    worker_module.wakeup()
    return {"source_id": str(source_id), "status": "uploaded"}


@router.post("/{course_id}/sources/{source_id}/reindex")
def reindex_source(course_id: UUID, source_id: UUID) -> dict[str, str]:
    require_course(course_id)
    if not sources_repo.reindex_source(course_id, source_id):
        raise HTTPException(
            status.HTTP_409_CONFLICT, "source is not indexed or does not exist"
        )
    worker_module.wakeup()
    return {"source_id": str(source_id), "status": "uploaded"}


@router.delete(
    "/{course_id}/sources/{source_id}", status_code=status.HTTP_204_NO_CONTENT
)
def delete_source(course_id: UUID, source_id: UUID) -> None:
    """Remove one file and everything derived from it (chunks,
    embeddings, run history). Immediate — sources have no trash; the
    course does."""
    require_course(course_id)
    if not sources_repo.delete_source(course_id, source_id):
        raise HTTPException(status.HTTP_404_NOT_FOUND, "source not found")
