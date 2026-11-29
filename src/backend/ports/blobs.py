"""Where uploaded source files are kept.

A stored file is addressed by (course_id, source_id). The bytes may be
stored compressed (`stored_encoding`), and every read is bounded by
`max_decompressed_bytes` so a crafted upload can't expand without limit.
Desktop writes under the data folder (`common/storage.py`); the web edition
writes to object storage (a filesystem stand-in in V1, DE-06). Neither
lets a caller choose a path: names are server-generated.
"""

from __future__ import annotations

from collections.abc import Generator
from contextlib import AbstractContextManager
from pathlib import Path
from typing import BinaryIO, Protocol
from uuid import UUID


class BlobStore(Protocol):
    def write_from_temp(self, course_id: UUID, source_id: UUID, temp: Path) -> str:
        """Move a finished temp file into storage atomically. Returns the
        stored file's URI, recorded on the source row."""
        ...

    def read(
        self,
        course_id: UUID,
        source_id: UUID,
        stored_encoding: str | None,
        *,
        max_decompressed_bytes: int,
    ) -> bytes: ...

    def iter(
        self,
        course_id: UUID,
        source_id: UUID,
        stored_encoding: str | None,
        *,
        max_decompressed_bytes: int,
    ) -> Generator[bytes, None, None]: ...

    def open(
        self,
        course_id: UUID,
        source_id: UUID,
        stored_encoding: str | None,
        *,
        max_decompressed_bytes: int,
    ) -> AbstractContextManager[BinaryIO]: ...

    def remove(self, course_id: UUID, source_id: UUID) -> None: ...

    def remove_course(self, course_id: UUID) -> None: ...
