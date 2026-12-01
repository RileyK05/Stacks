"""Taking a course out of the cloud (golden rule 4: the user owns their data).

`GET /api/courses/{course_id}/archive` streams the course as one `.course`
file: every source's original bytes, the chats, the study material with its
versions, and the passages they cite. It is the same format the desktop app
exports and imports (`common/course_archive.py`), so a course that lives on
the web can always be opened on a computer.

The desktop writes its export to the Downloads folder; a browser gets a
download instead. The file is built in its own temporary folder, which is
removed however the response ends: sent in full, abandoned by the client, or
never started. A folder a crash left behind is swept by a later download.

Importing a `.course` file is not offered here: an archive is untrusted
input, and the web edition has no plan-aware bound for one yet.
"""

from __future__ import annotations

import shutil
import tempfile
import time
from collections.abc import Iterator
from pathlib import Path
from urllib.parse import quote
from uuid import UUID

from fastapi import APIRouter, HTTPException, Request, status
from fastapi.responses import StreamingResponse
from src.backend.api.deps import require_course
from src.backend.common import course_archive
from src.backend.editions.web.config import load_auth
from src.backend.editions.web.identity import limit
from src.backend.ports.actor import bound

router = APIRouter(tags=["data"])

MEDIA_TYPE = "application/vnd.stacks.course+zip"
FOLDER_PREFIX = "stacks-export-"
STALE_AFTER_SECONDS = 3600
CHUNK_BYTES = 256 * 1024


def sweep_stale_exports(now: float | None = None) -> None:
    """Remove export folders older than an hour. A finished or abandoned
    download removes its own; this catches one orphaned by a killed process."""
    cutoff = (time.time() if now is None else now) - STALE_AFTER_SECONDS
    for folder in Path(tempfile.gettempdir()).glob(f"{FOLDER_PREFIX}*"):
        try:
            if folder.is_dir() and folder.stat().st_mtime < cutoff:
                shutil.rmtree(folder, ignore_errors=True)
        except OSError:
            continue


def stream_then_remove(path: Path, folder: Path) -> Iterator[bytes]:
    """The file's bytes, then its folder is gone. The `finally` also runs
    when the response is dropped mid-way and the generator is closed."""
    try:
        with path.open("rb") as handle:
            while chunk := handle.read(CHUNK_BYTES):
                yield chunk
    finally:
        shutil.rmtree(folder, ignore_errors=True)


def _attachment(filename: str) -> str:
    encoded = quote(filename)
    if encoded == filename:
        return f'attachment; filename="{filename}"'
    return f"attachment; filename*=utf-8''{encoded}"


@router.get("/courses/{course_id}/archive", response_class=StreamingResponse)
def download_course(course_id: UUID, request: Request) -> StreamingResponse:
    # The owner check comes first: another account's course is not found,
    # and never costs this server an export.
    require_course(course_id)
    actor = bound()
    limit(
        request,
        "export",
        load_auth().rate_limits.export_per_minute,
        str(actor.owner_id) if actor else None,
    )
    sweep_stale_exports()
    folder = Path(tempfile.mkdtemp(prefix=FOLDER_PREFIX))
    try:
        result = course_archive.export_course(course_id, folder)
    except LookupError as err:
        shutil.rmtree(folder, ignore_errors=True)
        raise HTTPException(status.HTTP_404_NOT_FOUND, "course not found") from err
    except course_archive.SourceArchiveIntegrityError as err:
        shutil.rmtree(folder, ignore_errors=True)
        raise HTTPException(status.HTTP_409_CONFLICT, str(err)) from err
    except BaseException:
        shutil.rmtree(folder, ignore_errors=True)
        raise
    return StreamingResponse(
        stream_then_remove(result.path, folder),
        media_type=MEDIA_TYPE,
        headers={
            "Content-Disposition": _attachment(result.path.name),
            "Content-Length": str(result.size_bytes),
        },
    )
