"""Desktop adapters: thin, late-bound wrappers over the existing seams.

Late binding is deliberate. `secrets.get_api_key`, `storage.read_stored`,
`usage_repo.check_cloud_budget` and friends are looked up on their modules
at every call, so a monkeypatched seam in a test (or a future fix in that
module) takes effect through the port without a second code path.
"""

from __future__ import annotations

import logging
import sqlite3
from collections.abc import Generator
from contextlib import AbstractContextManager
from pathlib import Path
from typing import Any, BinaryIO
from uuid import UUID

from src.backend.ports.database import Dialect
from src.backend.ports.jobs import Service

logger = logging.getLogger(__name__)


class SQLiteDatabase:
    @property
    def dialect(self) -> Dialect:
        return "sqlite"

    def connection(self) -> AbstractContextManager[Any]:
        from src.backend.common import db

        return db.sqlite_connection()

    def is_busy_error(self, error: BaseException) -> bool:
        if not isinstance(error, sqlite3.OperationalError):
            return False
        message = str(error).lower()
        return "locked" in message or "busy" in message

    def is_unique_violation(self, error: BaseException) -> bool:
        return isinstance(error, sqlite3.IntegrityError) and "UNIQUE" in str(error)

    def is_missing_table_error(self, error: BaseException) -> bool:
        return isinstance(error, sqlite3.OperationalError) and (
            "no such table" in str(error).lower()
        )

    def change_token(self, conn: Any) -> tuple[int, ...] | None:
        """Its own writes (`total_changes`) and other connections' commits
        (`data_version`)."""
        version = conn.execute("PRAGMA data_version").fetchone()
        row = version
        value = next(iter(row.values())) if isinstance(row, dict) else row[0]
        return (conn.total_changes, int(value))


class KeychainSecretStore:
    def get(self, name: str) -> str | None:
        from src.backend.common import secrets

        return secrets.get_api_key(name)

    def set(self, name: str, value: str) -> None:
        from src.backend.common import secrets

        secrets.set_api_key(name, value)

    def delete(self, name: str) -> None:
        from src.backend.common import secrets

        secrets.delete_api_key(name)


class LocalBlobStore:
    def write_from_temp(self, course_id: UUID, source_id: UUID, temp: Path) -> str:
        from src.backend.common import storage

        return str(storage.write_stored_from_temp(course_id, source_id, temp))

    def read(
        self,
        course_id: UUID,
        source_id: UUID,
        stored_encoding: str | None,
        *,
        max_decompressed_bytes: int,
    ) -> bytes:
        from src.backend.common import storage

        return storage.read_stored(
            course_id,
            source_id,
            stored_encoding,
            max_decompressed_bytes=max_decompressed_bytes,
        )

    def iter(
        self,
        course_id: UUID,
        source_id: UUID,
        stored_encoding: str | None,
        *,
        max_decompressed_bytes: int,
    ) -> Generator[bytes, None, None]:
        from src.backend.common import storage

        return storage.iter_stored(
            course_id,
            source_id,
            stored_encoding,
            max_decompressed_bytes=max_decompressed_bytes,
        )

    def open(
        self,
        course_id: UUID,
        source_id: UUID,
        stored_encoding: str | None,
        *,
        max_decompressed_bytes: int,
    ) -> AbstractContextManager[BinaryIO]:
        from src.backend.common import storage

        return storage.open_stored(
            course_id,
            source_id,
            stored_encoding,
            max_decompressed_bytes=max_decompressed_bytes,
        )

    def remove(self, course_id: UUID, source_id: UUID) -> None:
        from src.backend.common import storage

        storage.remove_stored(course_id, source_id)

    def remove_course(self, course_id: UUID) -> None:
        from src.backend.common import storage

        storage.remove_course_directory(course_id)


class LocalCostMeter:
    """The user's own optional monthly cloud budget. Local models are free,
    so a local call is never checked."""

    def check(
        self, *, task: str, provider: str, is_local: bool, connection: str = ""
    ) -> None:
        del task, provider, connection
        if is_local:
            return
        from src.backend.common import usage_repo

        usage_repo.check_cloud_budget()

    def check_storage(self, *, course_id: UUID, incoming_bytes: int) -> None:
        del course_id, incoming_bytes

    def record(
        self,
        *,
        task: str,
        provider: str,
        model: str,
        input_tokens: int,
        output_tokens: int,
        course_id: UUID | None,
        is_local: bool,
        usage_reported: bool,
        cache_read_tokens: int,
        cache_write_tokens: int,
        connection: str = "",
    ) -> None:
        del connection
        from src.backend.common import usage_repo

        usage_repo.record(
            task=task,
            provider=provider,
            model=model,
            input_tokens=input_tokens,
            output_tokens=output_tokens,
            course_id=course_id,
            is_local=is_local,
            usage_reported=usage_reported,
            cache_read_tokens=cache_read_tokens,
            cache_write_tokens=cache_write_tokens,
        )


class InProcessJobs:
    def wake(self) -> None:
        from src.backend.ingest import worker

        worker.wakeup()

    def services(self) -> list[Service]:
        from src.backend.common import backups, maintenance, provider
        from src.backend.editions.desktop import account
        from src.backend.ingest import worker
        from src.backend.runtime import supervisor

        return [
            maintenance.run_forever,
            backups.run_forever,
            worker.run_forever,
            supervisor.run_forever,
            provider.release_encoders_forever,
            account.run_forever,
        ]


def run_migrations() -> None:
    from src.backend.common.migrate import migrate
    from src.backend.editions.desktop import account

    account.install()
    applied = migrate()
    if applied:
        logger.info("applied migrations: %s", ", ".join(applied))


def start_office_addin() -> None:
    from src.backend.office_addin import service as office_addin

    try:
        office_addin.start_if_connected()
    except Exception:
        logger.exception("could not start the Office add-in host")


def stop_office_addin() -> None:
    from src.backend.office_addin import service as office_addin

    try:
        office_addin.stop()
    except Exception:
        logger.exception("could not stop the Office add-in host")
