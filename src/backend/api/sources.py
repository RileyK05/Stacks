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
from src.backend.common.transcription_config import transcription_available
from src.backend.ingest import worker as worker_module
from src.backend.ingest.extract import (
    INGESTABLE_MIME_TYPES,
    PDFIUM_LOCK,
    SUPPORTED_FILES_HINT,
    TRANSCRIBABLE_MIME_TYPES,
    EmptyExtractionError,
    TranscriptionError,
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
    except (
        OfficeFileError,
        EmptyExtractionError,
        TranscriptionError,
        ValueError,
    ) as err:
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


class PageBox(BaseModel):
    x: float
    y: float
    width: float
    height: float


class PageSpan(PageBox):
    text: str
    line: int
    space: bool
    char_start: int
    char_end: int


class PageLayoutView(BaseModel):
    page: int
    page_count: int
    width: float
    height: float
    text_layer: bool
    text: str
    spans: list[PageSpan] = Field(default_factory=list)
    highlights: list[PageBox] = Field(default_factory=list)


class FigureView(PageBox):
    index: int
    width_px: int
    height_px: int
    data_url: str


class PageFiguresView(BaseModel):
    page: int
    page_count: int
    width: float
    height: float
    figures: list[FigureView] = Field(default_factory=list)


def _normalized_page_text(value: str) -> tuple[str, list[int]]:
    chars: list[str] = []
    index: list[int] = []
    for position, character in enumerate(value):
        if character.isspace():
            continue
        lowered = character.lower()
        if len(lowered) != 1:
            lowered = character
        chars.append(lowered)
        index.append(position)
    return "".join(chars), index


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
    if declared in TRANSCRIBABLE_MIME_TYPES and not transcription_available():
        raise HTTPException(
            status.HTTP_422_UNPROCESSABLE_CONTENT,
            "Audio and video need local Whisper transcription. Set the binary "
            "and model paths in configs/transcription.toml first.",
        )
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
    "/{course_id}/sources/{source_id}/pages/{page_number}/layout",
    response_model=PageLayoutView,
)
def source_pdf_layout(
    course_id: UUID,
    source_id: UUID,
    page_number: int,
    chunk_id: UUID | None = None,
) -> PageLayoutView:
    """Text boxes for one PDF page, plus the cited chunk's highlight boxes.

    The raster page stays the visual truth; these boxes let the reader put
    a selectable, searchable text layer over it and mark the exact words a
    citation points at. Scanned pages return `text_layer: false`.
    """
    import pypdfium2 as pdfium

    require_course(course_id)
    with connection() as conn:
        row = conn.execute(
            get("sources", "viewer_source"),
            {"course_id": course_id, "source_id": source_id},
        ).fetchone()
    if row is None or row["mime_type"] != "application/pdf":
        raise HTTPException(status.HTTP_404_NOT_FOUND, "PDF source not found")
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
            page = pdf[page_number - 1]
            width, height = page.get_size()
            textpage = page.get_textpage()
            try:
                text = textpage.get_text_range()
                spans: list[PageSpan] = []
                line = 0
                word_start: int | None = None
                word_end = 0
                word_box: tuple[float, float, float, float] | None = None
                word_top: float | None = None

                def flush(space: bool) -> None:
                    nonlocal word_start, word_box, word_top
                    if word_start is None or word_box is None:
                        return
                    left, bottom, right, top = word_box
                    spans.append(
                        PageSpan(
                            x=round(left, 2),
                            y=round(height - top, 2),
                            width=round(max(0.0, right - left), 2),
                            height=round(max(0.0, top - bottom), 2),
                            text=text[word_start:word_end],
                            line=line,
                            space=space,
                            char_start=word_start,
                            char_end=word_end,
                        )
                    )
                    word_start = None
                    word_box = None
                    word_top = None

                for char, character in enumerate(text):
                    if character in "\r\n":
                        flush(False)
                        line += 1
                        continue
                    if character.isspace():
                        flush(True)
                        continue
                    box = textpage.get_charbox(char, loose=True)
                    if not box:
                        continue
                    left, bottom, right, top = box
                    if word_start is None:
                        word_start = char
                        word_end = char + 1
                        word_box = (left, bottom, right, top)
                        word_top = top
                    elif word_top is not None and abs(top - word_top) > 2:
                        flush(False)
                        line += 1
                        word_start = char
                        word_end = char + 1
                        word_box = (left, bottom, right, top)
                        word_top = top
                    else:
                        word_end = char + 1
                        assert word_box is not None
                        old_left, old_bottom, old_right, old_top = word_box
                        word_box = (
                            min(old_left, left),
                            min(old_bottom, bottom),
                            max(old_right, right),
                            max(old_top, top),
                        )
                flush(False)
            finally:
                textpage.close()
        except pdfium.PdfiumError as err:
            raise HTTPException(422, "This PDF page could not be read.") from err
        finally:
            pdf.close()

    highlights: list[PageBox] = []
    if chunk_id is not None:
        with connection() as conn:
            passage = conn.execute(
                get("sources", "viewer_passage"),
                {
                    "course_id": course_id,
                    "source_id": source_id,
                    "chunk_id": chunk_id,
                },
            ).fetchone()
        if passage is not None and passage["text"].strip():
            page_norm, page_index = _normalized_page_text(text)
            target, _ = _normalized_page_text(passage["text"])
            found = page_norm.find(target) if target else -1
            if found < 0 and target:
                # A passage that crosses a page boundary keeps only its
                # first words on this page.
                prefix = "".join(target[:160])
                found = page_norm.find(prefix) if prefix else -1
                if found >= 0:
                    target = prefix
            if found >= 0 and target:
                start = page_index[found]
                end = page_index[min(found + len(target) - 1, len(page_index) - 1)]
                highlights = [
                    PageBox(
                        x=span.x,
                        y=span.y,
                        width=span.width,
                        height=span.height,
                    )
                    for span in spans
                    if span.char_end > start and span.char_start <= end
                ]
    return PageLayoutView(
        page=page_number,
        page_count=page_count,
        width=round(width, 2),
        height=round(height, 2),
        text_layer=bool(text.strip()),
        text=text,
        spans=spans,
        highlights=highlights,
    )


@router.get(
    "/{course_id}/sources/{source_id}/pages/{page_number}/figures",
    response_model=PageFiguresView,
)
def source_pdf_figures(
    course_id: UUID, source_id: UUID, page_number: int
) -> PageFiguresView:
    """Images on one PDF page, as small PNG data URLs.

    Logos, rules and one-pixel masks are dropped by a size floor. These are
    page evidence, not OCR input; the source page and bounding box stay
    attached so a figure can be cited visually.
    """
    import base64
    import io

    import pypdfium2 as pdfium
    from pypdfium2 import raw as pdfium_raw

    require_course(course_id)
    with connection() as conn:
        row = conn.execute(
            get("sources", "viewer_source"),
            {"course_id": course_id, "source_id": source_id},
        ).fetchone()
    if row is None or row["mime_type"] != "application/pdf":
        raise HTTPException(status.HTTP_404_NOT_FOUND, "PDF source not found")
    figures: list[FigureView] = []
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
            page = pdf[page_number - 1]
            width, height = page.get_size()
            objects = list(page.get_objects(filter=[pdfium_raw.FPDF_PAGEOBJ_IMAGE]))
            for index, obj in enumerate(objects):
                try:
                    left, bottom, right, top = obj.get_bounds()
                    px_width, px_height = obj.get_px_size()
                except Exception:  # noqa: BLE001 - one malformed image only
                    continue
                box_width, box_height = right - left, top - bottom
                if (
                    box_width < 24
                    or box_height < 24
                    or px_width < 24
                    or px_height < 24
                    or box_width * box_height < 1_200
                ):
                    continue
                try:
                    bitmap = obj.get_bitmap(render=True)
                    image = bitmap.to_pil()
                    if image.width > 1_200 or image.height > 1_200:
                        image.thumbnail((1_200, 1_200))
                    buffer = io.BytesIO()
                    image.save(buffer, format="PNG", optimize=True)
                except Exception:  # noqa: BLE001
                    continue
                payload = buffer.getvalue()
                if not payload:
                    continue
                figures.append(
                    FigureView(
                        index=index,
                        x=round(left, 2),
                        y=round(height - top, 2),
                        width=round(box_width, 2),
                        height=round(box_height, 2),
                        width_px=image.width,
                        height_px=image.height,
                        data_url=(
                            "data:image/png;base64,"
                            + base64.b64encode(payload).decode("ascii")
                        ),
                    )
                )
                if len(figures) >= 8:
                    break
        finally:
            pdf.close()
    return PageFiguresView(
        page=page_number,
        page_count=page_count,
        width=round(width, 2),
        height=round(height, 2),
        figures=figures,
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
