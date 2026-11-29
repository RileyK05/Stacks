"""The ports and the desktop edition (src/backend/ports, editions/desktop).

Phase 1 of docs/plan-v1-goal.md: the core reaches the keychain, database,
stored files, jobs and metering only through ports, and the desktop edition
reproduces exactly today's behavior.
"""

from __future__ import annotations

import sqlite3
import threading
from collections.abc import Iterator
from dataclasses import replace
from uuid import UUID

import pytest
from fastapi.testclient import TestClient
from src.backend import ports
from src.backend.editions.desktop import desktop_edition, desktop_routers
from src.backend.editions.desktop.adapters import (
    InProcessJobs,
    KeychainSecretStore,
    LocalBlobStore,
    LocalCostMeter,
    SQLiteDatabase,
)
from src.backend.editions.desktop.identity import (
    LOCAL_OWNER_KEY,
    local_actor,
    local_owner_id,
)


@pytest.fixture
def restore_edition() -> Iterator[None]:
    yield
    ports.use_edition(None)


def test_the_default_edition_is_desktop() -> None:
    edition = ports.active()
    assert edition.name == "desktop"
    assert isinstance(edition.database, SQLiteDatabase)
    assert isinstance(edition.secrets, KeychainSecretStore)
    assert isinstance(edition.blobs, LocalBlobStore)
    assert isinstance(edition.jobs, InProcessJobs)
    assert isinstance(edition.costs, LocalCostMeter)
    assert ports.database().dialect == "sqlite"


def test_the_api_mounts_exactly_the_editions_routers() -> None:
    from fastapi import FastAPI
    from src.backend.main import create_api

    only_routers = FastAPI()
    for router in desktop_routers():
        only_routers.include_router(router)
    expected = set(only_routers.openapi()["paths"])
    mounted = set(create_api().openapi()["paths"])
    assert expected
    assert mounted - expected == {"/health"}
    assert expected - mounted == set()


def test_an_installed_edition_replaces_the_adapters(restore_edition: None) -> None:
    from src.backend.ingest.pipeline import is_transient_error

    class AlwaysBusy(SQLiteDatabase):
        def is_busy_error(self, error: BaseException) -> bool:
            return True

    ports.use_edition(replace(desktop_edition(), database=AlwaysBusy()))
    assert is_transient_error(ValueError("anything"))
    ports.use_edition(None)
    assert not is_transient_error(ValueError("anything"))


def test_the_local_owner_is_created_once_and_kept() -> None:
    from src.backend.common import settings_repo

    first = local_owner_id()
    assert local_owner_id() == first
    assert UUID(settings_repo.get_setting(LOCAL_OWNER_KEY)) == first


def test_concurrent_first_calls_agree_on_one_owner() -> None:
    seen: list[UUID] = []
    lock = threading.Lock()

    def resolve() -> None:
        owner = local_owner_id()
        with lock:
            seen.append(owner)

    threads = [threading.Thread(target=resolve) for _ in range(6)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert len(set(seen)) == 1


def test_the_local_actor_is_the_local_owner() -> None:
    actor = local_actor()
    assert actor.owner_id == local_owner_id()
    assert (actor.edition, actor.authenticated_by) == ("desktop", "app_token")


def test_adapters_reach_the_seams_at_call_time(monkeypatch) -> None:
    from src.backend.common import secrets

    store: dict[str, str] = {}
    monkeypatch.setattr(secrets, "get_api_key", store.get)
    monkeypatch.setattr(secrets, "set_api_key", store.__setitem__)
    monkeypatch.setattr(secrets, "delete_api_key", lambda name: store.pop(name, None))

    ports.secrets().set("openai", "k-123")
    assert ports.secrets().get("openai") == "k-123"
    ports.secrets().delete("openai")
    assert ports.secrets().get("openai") is None


def test_sqlite_errors_are_classified() -> None:
    database = SQLiteDatabase()
    assert database.is_busy_error(sqlite3.OperationalError("database is locked"))
    assert not database.is_busy_error(sqlite3.OperationalError("no such table: x"))
    assert database.is_missing_table_error(sqlite3.OperationalError("no such table: x"))
    assert database.is_unique_violation(
        sqlite3.IntegrityError("UNIQUE constraint failed: sources.file_hash")
    )
    assert not database.is_unique_violation(
        sqlite3.IntegrityError("FOREIGN KEY constraint failed")
    )
    assert not database.is_busy_error(ValueError("locked"))


def test_the_desktop_meter_checks_only_cloud_calls(monkeypatch) -> None:
    from src.backend.common import usage_repo

    checked: list[str] = []
    monkeypatch.setattr(usage_repo, "check_cloud_budget", lambda: checked.append("x"))
    meter = LocalCostMeter()
    meter.check(task="tutor_answer", provider="local", is_local=True)
    assert checked == []
    meter.check(task="tutor_answer", provider="openai", is_local=False)
    assert checked == ["x"]


def test_blob_round_trip_through_the_port(tmp_path) -> None:
    from uuid import uuid4

    course_id, source_id = uuid4(), uuid4()
    temp = tmp_path / "upload.bin"
    temp.write_bytes(b"lecture one")
    uri = ports.blobs().write_from_temp(course_id, source_id, temp)
    assert uri.endswith(f"{source_id}.bin")
    blobs = ports.blobs()
    assert blobs.read(course_id, source_id, None, max_decompressed_bytes=100) == (
        b"lecture one"
    )
    assert b"".join(blobs.iter(course_id, source_id, None, max_decompressed_bytes=100))
    with blobs.open(course_id, source_id, None, max_decompressed_bytes=100) as stream:
        assert stream.read() == b"lecture one"
    blobs.remove(course_id, source_id)
    with pytest.raises(FileNotFoundError):
        blobs.read(course_id, source_id, None, max_decompressed_bytes=100)


def test_the_lifespan_runs_the_editions_hooks_in_order(restore_edition: None) -> None:
    from src.backend.main import create_app

    calls: list[str] = []

    class NoJobs:
        def wake(self) -> None:
            calls.append("wake")

        def services(self) -> list:
            return []

    ports.use_edition(
        replace(
            desktop_edition(),
            jobs=NoJobs(),
            startup=[lambda: calls.append("migrate"), lambda: calls.append("office")],
            shutdown=[lambda: calls.append("stop")],
        )
    )
    with TestClient(create_app()) as app_client:
        assert app_client.get("/api/health").status_code in (200, 401)
        assert calls == ["migrate", "office"]
    assert calls == ["migrate", "office", "stop"]
