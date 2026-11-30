"""Desktop sign-in and sync (phase 7).

Two SQLite desktops and one in-process web hub on Postgres
(STACKS_TEST_PG_DSN), in one process. Each side has its own data folder and
database; `World.on(side)` switches the environment and the active edition,
and the desktops reach the hub through its test client with their own
bearer tokens. Security rule 14 (the hub checks every pushed row's
ownership and rejects the whole batch) and the DE-04 default (no course
syncs until switched on) are covered here.
"""

from __future__ import annotations

import base64
import hashlib
import io
import json
import os
import re
import shutil
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any
from uuid import UUID, uuid4

import pytest
from fastapi.testclient import TestClient
from src.backend.common.schemas.base import SourceType
from tests.conftest import _reset_postgres, needs_postgres

pytestmark = needs_postgres

PASSWORD = "correct horse battery"  # scan-secrets: allow


@dataclass
class Side:
    name: str
    env: dict[str, str]
    edition: Any
    token: str | None = None
    account_id: str | None = None


@dataclass
class World:
    server: Side
    client: TestClient
    desktops: dict[str, Side] = field(default_factory=dict)
    current: str = ""

    def on(self, side: Side) -> None:
        from src.backend import ports
        from src.backend.common import db

        os.environ.update(side.env)
        ports.use_edition(side.edition)
        db.forget_local_owner()
        self.current = side.name

    @contextmanager
    def at(self, side: Side) -> Iterator[None]:
        previous = self.current
        self.on(side)
        try:
            yield
        finally:
            back = self.desktops.get(previous) or (
                self.server if previous == "server" else None
            )
            if back is not None:
                self.on(back)

    def request(
        self, method: str, path: str, token: str | None = None, **kwargs: Any
    ) -> Any:
        headers = kwargs.pop("headers", {})
        if token:
            headers["Authorization"] = f"Bearer {token}"
        with self.at(self.server):
            return self.client.request(method, path, headers=headers, **kwargs)


class HubTransport:
    """The sync client's transport, over the hub's test client."""

    def __init__(self, world: World, desk: Side) -> None:
        self.world, self.desk = world, desk

    def _check(self, response: Any) -> Any:
        from src.backend.sync.client import SyncHttpError

        if response.status_code >= 400:
            detail = response.json().get("detail", "") if response.content else ""
            raise SyncHttpError(response.status_code, str(detail))
        return response

    def post(self, path: str, body: dict[str, Any]) -> dict[str, Any]:
        r = self.world.request("POST", "/api" + path, self.desk.token, json=body)
        return dict(self._check(r).json())

    def get(self, path: str, params: dict[str, Any]) -> dict[str, Any]:
        r = self.world.request("GET", "/api" + path, self.desk.token, params=params)
        return dict(self._check(r).json())

    def put_bytes(self, path: str, data: bytes) -> None:
        self._check(
            self.world.request("PUT", "/api" + path, self.desk.token, content=data)
        )

    def get_bytes(self, path: str) -> bytes:
        r = self.world.request("GET", "/api" + path, self.desk.token)
        return bytes(self._check(r).content)


@pytest.fixture
def world(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    _pg_schema: str,
    _migrated_template: Path,
) -> Iterator[World]:
    from cryptography.fernet import Fernet
    from src.backend import ports
    from src.backend.editions.desktop import desktop_edition
    from src.backend.editions.web import accounts, auth_api, config, identity
    from src.backend.editions.web.app import create_web_app

    _reset_postgres(_pg_schema, str(uuid4()))
    for key in ("APP_DATA_DIR", "DATABASE_PATH", "STORAGE_ROOT"):
        monkeypatch.setenv(key, os.environ.get(key, ""))
    monkeypatch.setenv("STACKS_PG_DSN", _pg_schema)
    monkeypatch.setenv("STACKS_KEY_ENCRYPTION_KEY", Fernet.generate_key().decode())
    monkeypatch.setenv("STACKS_COOKIE_SECURE", "0")
    fast = config.load_auth().model_copy(deep=True)
    fast.passwords.scrypt_n = 1024
    fast.rate_limits.auth_per_minute = 10_000
    fast.rate_limits.proxy_per_minute = 10_000
    for module in (accounts, auth_api, identity):
        monkeypatch.setattr(module, "load_auth", lambda fast=fast: fast)
    from src.backend.editions.web import sync_api

    monkeypatch.setattr(sync_api, "load_auth", lambda: fast)
    identity.LIMITER.reset()
    accounts.OUTBOX.clear()

    def side_env(name: str) -> dict[str, str]:
        root = tmp_path / name
        root.mkdir()
        return {
            "APP_DATA_DIR": str(root),
            "DATABASE_PATH": str(root / "stacks.db"),
            "STORAGE_ROOT": str(root / "raw"),
        }

    server = Side("server", side_env("server"), None)
    os.environ.update(server.env)
    try:
        app = create_web_app()
    except BaseException:
        ports.use_edition(None)
        raise
    server.edition = ports.active()
    desktops = {}
    for name in ("a", "b"):
        env = side_env(name)
        shutil.copyfile(_migrated_template, env["DATABASE_PATH"])
        desktops[name] = Side(name, env, desktop_edition())
    with TestClient(app, base_url="http://testserver") as client:
        w = World(server, client, desktops, "server")
        try:
            yield w
        finally:
            ports.use_edition(None)


# --- helpers ---------------------------------------------------------------------


def _account(world: World, email: str) -> tuple[str, str]:
    """Register, verify and sign in a desktop session: (account id, token)."""
    from src.backend.editions.web import accounts

    r = world.request(
        "POST", "/api/auth/register", json={"email": email, "password": PASSWORD}
    )
    assert r.status_code == 202
    body = next(b for _, s, b in reversed(accounts.OUTBOX) if "Confirm" in s)
    token = re.search(r"token=([\w-]+)", body).group(1)  # type: ignore[union-attr]
    assert (
        world.request("POST", "/api/auth/verify", json={"token": token}).status_code
        == 200
    )
    login = world.request(
        "POST",
        "/api/auth/login",
        json={"email": email, "password": PASSWORD, "client": "desktop"},
    ).json()
    world.client.cookies.clear()
    me = world.request("GET", "/api/auth/me", login["access_token"]).json()
    return me["account_id"], login["access_token"]


def _sign_in(world: World, desk: Side, account_id: str, token: str, email: str) -> None:
    from src.backend.common.db import connection
    from src.backend.sync import linking

    desk.account_id, desk.token = account_id, token
    with world.at(desk), connection() as conn:
        linking.link(conn, account_id, email, "http://testserver")
        conn.commit()


def _sync(world: World, desk: Side) -> Any:
    from src.backend.sync import client

    with world.at(desk):
        return client.sync_round(HubTransport(world, desk))


def _cloud(world: World, desk: Side, course_id: UUID, on: bool = True) -> None:
    from src.backend.common.db import connection
    from src.backend.sync import linking

    with world.at(desk), connection() as conn:
        conn.execute("BEGIN IMMEDIATE")
        linking.set_course(conn, str(course_id), on)
        conn.commit()


def _course_with_chat(world: World, desk: Side, name: str) -> tuple[UUID, UUID]:
    from src.backend.common import conversations_repo, courses_repo
    from src.backend.common.db import connection

    with world.at(desk):
        course = courses_repo.create_course(name)
        chat = conversations_repo.create(course.course_id, "Cells")
        with connection() as conn:
            conversations_repo.add_turn(
                conn,
                chat.conversation_id,
                question="What is a cell?",
                answer="The smallest unit of life.",
                trace_id=None,
                payload={},
            )
            conn.commit()
    return course.course_id, chat.conversation_id


def _rows(world: World, desk: Side, sql: str, **params: Any) -> list[dict[str, Any]]:
    from src.backend.common.db import connection

    with world.at(desk), connection() as conn:
        return [dict(r) for r in conn.execute(sql, params).fetchall()]


def _setup_pair(world: World) -> tuple[Side, Side, str]:
    a, b = world.desktops["a"], world.desktops["b"]
    account_id, token = _account(world, "pair@example.edu")
    _sign_in(world, a, account_id, token, "pair@example.edu")
    _sign_in(world, b, account_id, token, "pair@example.edu")
    return a, b, account_id


# --- tests -----------------------------------------------------------------------


def test_a_desktop_that_never_signs_in_logs_nothing(world: World) -> None:
    a = world.desktops["a"]
    _course_with_chat(world, a, "Biology")
    assert _rows(world, a, "SELECT COUNT(*) AS n FROM change_log")[0]["n"] == 0
    assert _rows(world, a, "SELECT key FROM app_settings WHERE key LIKE 'sync.%'") == []


def test_linking_reowns_every_local_row_to_the_account(world: World) -> None:
    a = world.desktops["a"]
    course_id, _ = _course_with_chat(world, a, "Biology")
    account_id, token = _account(world, "link@example.edu")
    _sign_in(world, a, account_id, token, "link@example.edu")
    from src.backend.sync import linking

    with world.at(a):
        from src.backend.common.db import connection

        with connection() as conn:
            tables = linking.owned_tables(conn)
            for table in tables:
                others = conn.execute(
                    f'SELECT COUNT(*) AS n FROM "{table}" WHERE owner_id IS NOT :a',
                    {"a": account_id},
                ).fetchone()["n"]
                assert others == 0, table
            assert linking.setting(conn, linking.OWNER) == account_id
    # Nothing syncs until the course is switched on (DE-04).
    assert _sync(world, a).pushed == 0
    r = world.request("GET", "/api/courses", token)
    assert r.json() == []
    _cloud(world, a, course_id)
    assert _sync(world, a).pushed > 0
    names = [c["name"] for c in world.request("GET", "/api/courses", token).json()]
    assert names == ["Biology"]


def test_linking_to_an_account_with_web_data_merges_both(world: World) -> None:
    a = world.desktops["a"]
    account_id, token = _account(world, "merge@example.edu")
    web_course = world.request(
        "POST", "/api/courses", token, json={"name": "From the web"}
    )
    assert web_course.status_code == 201
    desk_course, _ = _course_with_chat(world, a, "From the desktop")
    _sign_in(world, a, account_id, token, "merge@example.edu")
    _cloud(world, a, desk_course)
    _sync(world, a)
    on_web = {c["name"] for c in world.request("GET", "/api/courses", token).json()}
    assert on_web == {"From the web", "From the desktop"}
    on_desk = {r["name"] for r in _rows(world, a, "SELECT name FROM courses")}
    assert on_desk == {"From the web", "From the desktop"}


def test_two_desktops_edit_offline_and_converge(world: World) -> None:
    from src.backend.common import conversations_repo, courses_repo
    from src.backend.common.db import connection

    a, b, _ = _setup_pair(world)
    course_id, chat_id = _course_with_chat(world, a, "Biology")
    _cloud(world, a, course_id)
    _sync(world, a)
    _sync(world, b)
    assert [r["name"] for r in _rows(world, b, "SELECT name FROM courses")] == [
        "Biology"
    ]
    assert len(_rows(world, b, "SELECT * FROM messages")) == 2

    # Offline on both sides: A renames the course, B asks another question.
    with world.at(b), connection() as conn:
        conversations_repo.add_turn(
            conn,
            chat_id,
            question="And a nucleus?",
            answer="It holds DNA.",
            trace_id=None,
            payload={},
        )
        conn.commit()
    with world.at(a):
        courses_repo.rename_course(course_id, "Cell Biology")

    for desk in (a, b, a):
        _sync(world, desk)
    for desk in (a, b):
        assert [r["name"] for r in _rows(world, desk, "SELECT name FROM courses")] == [
            "Cell Biology"
        ], desk.name
        texts = sorted(
            r["text"] for r in _rows(world, desk, "SELECT text FROM messages")
        )
        assert texts == sorted(
            [
                "What is a cell?",
                "The smallest unit of life.",
                "And a nucleus?",
                "It holds DNA.",
            ]
        ), desk.name
    # The web sees the same course.
    assert [
        c["name"] for c in world.request("GET", "/api/courses", a.token).json()
    ] == ["Cell Biology"]


def test_the_later_edit_wins_by_clock_not_by_sync_order(world: World) -> None:
    from src.backend.common import courses_repo

    a, b, _ = _setup_pair(world)
    course_id, _ = _course_with_chat(world, a, "Biology")
    _cloud(world, a, course_id)
    _sync(world, a)
    _sync(world, b)
    with world.at(b):
        courses_repo.rename_course(course_id, "Earlier (B)")
    with world.at(a):
        courses_repo.rename_course(course_id, "Later (A)")
    # B syncs last, but A's edit is newer.
    _sync(world, a)
    _sync(world, b)
    _sync(world, a)
    for desk in (a, b):
        assert _rows(world, desk, "SELECT name FROM courses")[0]["name"] == "Later (A)"


def test_a_delete_on_one_side_reaches_the_other(world: World) -> None:
    from src.backend.common import conversations_repo

    a, b, _ = _setup_pair(world)
    course_id, chat_id = _course_with_chat(world, a, "Biology")
    _cloud(world, a, course_id)
    _sync(world, a)
    _sync(world, b)
    with world.at(b):
        assert conversations_repo.delete(course_id, chat_id)
    _sync(world, b)
    _sync(world, a)
    for desk in (a, b):
        assert _rows(world, desk, "SELECT * FROM conversations") == []
        assert _rows(world, desk, "SELECT * FROM messages") == []
    r = world.request("GET", f"/api/courses/{course_id}/conversations", a.token)
    assert r.json() == []


def test_concurrent_artifact_edits_keep_both_versions(world: World) -> None:
    from src.backend.common import artifacts_repo

    a, b, _ = _setup_pair(world)
    course_id, _ = _course_with_chat(world, a, "Biology")
    with world.at(a):
        artifact = artifacts_repo.create(
            course_id, kind="doc", title="Notes", content={"markdown": "v1"}
        )
    _cloud(world, a, course_id)
    _sync(world, a)
    _sync(world, b)
    for desk, text in ((a, "edit from A"), (b, "edit from B")):
        with world.at(desk):
            artifacts_repo.save(
                course_id,
                artifact.artifact_id,
                expected_version=1,
                title="Notes",
                content={"markdown": text},
                sources=[],
                author="you",
            )
    for desk in (a, b, a, b):
        _sync(world, desk)
    for desk in (a, b):
        rows = _rows(
            world,
            desk,
            "SELECT version, content FROM artifact_versions ORDER BY version",
        )
        contents = [
            (
                r["content"]
                if isinstance(r["content"], dict)
                else json.loads(r["content"])
            )["markdown"]
            for r in rows
        ]
        assert [r["version"] for r in rows] == [1, 2, 3], desk.name
        assert contents[0] == "v1"
        assert sorted(contents[1:]) == ["edit from A", "edit from B"], desk.name
    assert _rows(
        world, a, "SELECT version, content FROM artifact_versions ORDER BY version"
    ) == _rows(
        world, b, "SELECT version, content FROM artifact_versions ORDER BY version"
    )


def test_files_upload_once_and_reach_the_other_desktop(world: World) -> None:
    from src.backend.common import sources_repo
    from src.backend.common.storage import storage_root

    a, b, _ = _setup_pair(world)
    course_id, _ = _course_with_chat(world, a, "Biology")
    content = b"Mitochondria make ATP."
    with world.at(a):
        source = sources_repo.upload_source(
            course_id,
            filename="notes.txt",
            mime_type="text/plain",
            source_type=SourceType.NOTES,
            stream=io.BytesIO(content),
        )
    _cloud(world, a, course_id)
    _sync(world, a)
    with world.at(world.server):
        stored = list(storage_root().rglob("*.bin"))
    assert len(stored) == 1
    _sync(world, b)
    [row] = _rows(world, b, "SELECT uri, file_hash FROM sources")
    assert row["uri"] is not None
    assert Path(row["uri"]).read_bytes() == content
    assert row["file_hash"] == hashlib.sha256(content).hexdigest()
    # A second round sends nothing again.
    assert _sync(world, a).pushed == 0
    del source


def test_a_file_that_does_not_match_its_source_is_refused(world: World) -> None:
    from src.backend.common import sources_repo

    a, _, _ = _setup_pair(world)
    course_id, _ = _course_with_chat(world, a, "Biology")
    with world.at(a):
        source = sources_repo.upload_source(
            course_id,
            filename="n.txt",
            mime_type="text/plain",
            source_type=SourceType.NOTES,
            stream=io.BytesIO(b"real"),
        )
    _cloud(world, a, course_id)
    with world.at(a):
        from src.backend.sync import client

        monkey = client._upload_blobs
        client._upload_blobs = lambda transport, ids: None  # type: ignore[assignment]
        try:
            client.sync_round(HubTransport(world, a))
        finally:
            client._upload_blobs = monkey  # type: ignore[assignment]
    r = world.request(
        "PUT", f"/api/sync/blobs/{source.source_id}", a.token, content=b"fake"
    )
    assert r.status_code == 422


def test_over_the_storage_cap_the_course_stays_local_and_says_why(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    from src.backend.common import sources_repo
    from src.backend.common.db import connection
    from src.backend.editions.web import config, metering
    from src.backend.sync import linking

    tiers = config.load_tiers().model_copy(deep=True)
    tiers.tiers["free"].max_course_storage_bytes = 8
    monkeypatch.setattr(metering, "load_tiers", lambda: tiers)
    a, _, _ = _setup_pair(world)
    big, _ = _course_with_chat(world, a, "Big files")
    small, _ = _course_with_chat(world, a, "Just chats")
    with world.at(a):
        sources_repo.upload_source(
            big,
            filename="book.txt",
            mime_type="text/plain",
            source_type=SourceType.NOTES,
            stream=io.BytesIO(b"x" * 64),
        )
    _cloud(world, a, big)
    _cloud(world, a, small)
    report = _sync(world, a)
    assert str(big) in report.local_only
    with world.at(a), connection() as conn:
        assert str(big) not in linking.setting(conn, linking.COURSES)
        assert "storage" in linking.setting(conn, linking.LOCAL_ONLY)[str(big)]
    names = {c["name"] for c in world.request("GET", "/api/courses", a.token).json()}
    assert "Just chats" in names
    # Nothing local was deleted.
    assert len(_rows(world, a, "SELECT * FROM sources")) == 1


def test_a_crafted_cross_account_push_is_rejected_whole(world: World) -> None:
    a = world.desktops["a"]
    victim_id, victim_token = _account(world, "victim@example.edu")
    _sign_in(world, a, victim_id, victim_token, "victim@example.edu")
    course_id, chat_id = _course_with_chat(world, a, "Private")
    _cloud(world, a, course_id)
    _sync(world, a)
    _, attacker = _account(world, "attacker@example.edu")
    clock = "2030-01-01T00:00:00.000000Z"
    mine = str(uuid4())
    own_course = {
        "table": "courses",
        "key": [mine],
        "op": "upsert",
        "clock": clock,
        "row": {"course_id": mine, "name": "Mine", "created_at": clock},
    }
    attacks = [
        # Take over the victim's course by pushing its key.
        {
            "table": "courses",
            "key": [str(course_id)],
            "op": "upsert",
            "clock": clock,
            "row": {"course_id": str(course_id), "name": "pwned", "created_at": clock},
        },
        # A conversation inside the victim's course.
        {
            "table": "conversations",
            "key": [str(uuid4())],
            "op": "upsert",
            "clock": clock,
            "row": {
                "conversation_id": None,
                "course_id": str(course_id),
                "title": "x",
                "created_at": clock,
                "updated_at": clock,
            },
        },
        # A message in the victim's conversation.
        {
            "table": "messages",
            "key": [str(uuid4())],
            "op": "upsert",
            "clock": clock,
            "row": {
                "message_id": None,
                "conversation_id": str(chat_id),
                "seq": 99,
                "role": "user",
                "text": "hi",
                "created_at": clock,
            },
        },
        # Delete the victim's course.
        {"table": "courses", "key": [str(course_id)], "op": "delete", "clock": clock},
        # A table that never syncs.
        {"table": "accounts", "key": [mine], "op": "delete", "clock": clock},
    ]
    for attack in attacks:
        if attack["op"] == "upsert":
            first_key = next(iter(attack["row"]))
            attack["row"][first_key] = attack["key"][0]
        r = world.request(
            "POST",
            "/api/sync/push",
            attacker,
            json={
                "device_id": "evil",
                "batch_id": str(uuid4()),
                "changes": [own_course, attack],
            },
        )
        assert r.status_code == 403, (attack, r.text)
        assert "doesn't own" in r.text or "does not sync" in r.text
    # Nothing from any rejected batch landed, not even the attacker's own row.
    assert world.request("GET", "/api/courses", attacker).json() == []
    names = [
        c["name"] for c in world.request("GET", "/api/courses", victim_token).json()
    ]
    assert names == ["Private"]
    convs = world.request(
        "GET", f"/api/courses/{course_id}/conversations", victim_token
    ).json()
    assert len(convs) == 1


def test_a_push_names_only_syncable_columns(world: World) -> None:
    _, token = _account(world, "cols@example.edu")
    cid = str(uuid4())
    clock = "2030-01-01T00:00:00.000000Z"
    for row in (
        {"course_id": cid, "name": "x", "created_at": clock, "owner_id": str(uuid4())},
        {"course_id": cid, "name": "x", "created_at": clock, 'name" = 1; --': "x"},
    ):
        r = world.request(
            "POST",
            "/api/sync/push",
            token,
            json={
                "device_id": "d",
                "batch_id": str(uuid4()),
                "changes": [
                    {
                        "table": "courses",
                        "key": [cid],
                        "op": "upsert",
                        "clock": clock,
                        "row": row,
                    }
                ],
            },
        )
        assert r.status_code == 403, r.text


def test_replaying_a_batch_changes_nothing(world: World) -> None:
    _, token = _account(world, "replay@example.edu")
    cid = str(uuid4())
    clock = "2030-01-01T00:00:00.000000Z"
    body = {
        "device_id": "d1",
        "batch_id": "d1:0:5",
        "changes": [
            {
                "table": "courses",
                "key": [cid],
                "op": "upsert",
                "clock": clock,
                "row": {"course_id": cid, "name": "Once", "created_at": clock},
            }
        ],
    }
    first = world.request("POST", "/api/sync/push", token, json=body)
    body["changes"][0]["row"]["name"] = "Twice"
    second = world.request("POST", "/api/sync/push", token, json=body)
    assert first.json() == second.json()
    assert [c["name"] for c in world.request("GET", "/api/courses", token).json()] == [
        "Once"
    ]


def test_web_edits_reach_the_desktop(world: World) -> None:
    a, _, _ = _setup_pair(world)
    course_id, _ = _course_with_chat(world, a, "Biology")
    _cloud(world, a, course_id)
    _sync(world, a)
    r = world.request(
        "PATCH", f"/api/courses/{course_id}", a.token, json={"name": "Renamed on web"}
    )
    assert r.status_code == 200, r.text
    _sync(world, a)
    assert _rows(world, a, "SELECT name FROM courses")[0]["name"] == "Renamed on web"


# --- desktop sign-in -------------------------------------------------------------


def _verifier() -> tuple[str, str]:
    verifier = base64.urlsafe_b64encode(os.urandom(48)).rstrip(b"=").decode()
    digest = hashlib.sha256(verifier.encode()).digest()
    return verifier, base64.urlsafe_b64encode(digest).rstrip(b"=").decode()


def _browser_session(world: World, email: str) -> dict[str, str]:
    """A signed-in browser: its cookies plus the CSRF header."""
    _account(world, email)
    world.request(
        "POST", "/api/auth/login", json={"email": email, "password": PASSWORD}
    )
    return {"X-CSRF-Token": world.client.cookies.get("stacks_csrf") or ""}


def test_desktop_sign_in_is_a_one_time_pkce_code(world: World) -> None:
    csrf = _browser_session(world, "pkce@example.edu")
    verifier, challenge = _verifier()
    redirect = "http://127.0.0.1:53111/auth/callback"
    code = world.request(
        "POST",
        "/api/auth/desktop/authorize",
        headers=csrf,
        json={"code_challenge": challenge, "redirect_uri": redirect},
    )
    assert code.status_code == 200, code.text
    code_value = code.json()["code"]
    world.client.cookies.clear()
    wrong, _ = _verifier()
    bad = world.request(
        "POST",
        "/api/auth/desktop/token",
        json={"code": code_value, "code_verifier": wrong, "redirect_uri": redirect},
    )
    assert bad.status_code == 400
    # A failed try burns the code: the right verifier no longer works.
    again = world.request(
        "POST",
        "/api/auth/desktop/token",
        json={"code": code_value, "code_verifier": verifier, "redirect_uri": redirect},
    )
    assert again.status_code == 400


def test_desktop_sign_in_returns_desktop_tokens(world: World) -> None:
    csrf = _browser_session(world, "pkce2@example.edu")
    verifier, challenge = _verifier()
    redirect = "http://localhost:40111/auth/callback"
    code = world.request(
        "POST",
        "/api/auth/desktop/authorize",
        headers=csrf,
        json={"code_challenge": challenge, "redirect_uri": redirect},
    ).json()["code"]
    world.client.cookies.clear()
    tokens = world.request(
        "POST",
        "/api/auth/desktop/token",
        json={"code": code, "code_verifier": verifier, "redirect_uri": redirect},
    )
    assert tokens.status_code == 200
    body = tokens.json()
    assert body["access_token"] and body["refresh_token"]
    me = world.request("GET", "/api/auth/me", body["access_token"]).json()
    assert me["email"] == "pkce2@example.edu"


@pytest.mark.parametrize(
    "redirect",
    [
        "https://evil.example/cb",
        "http://evil.example:80/cb",
        "http://127.0.0.1.evil.example:80/cb",
        "http://127.0.0.1/cb",  # no port: not a loopback listener
        "http://user:pw@127.0.0.1:5000/cb",
    ],
)
def test_desktop_codes_only_go_to_a_loopback_address(
    world: World, redirect: str
) -> None:
    csrf = _browser_session(world, f"loop{abs(hash(redirect))}@example.edu")
    _, challenge = _verifier()
    r = world.request(
        "POST",
        "/api/auth/desktop/authorize",
        headers=csrf,
        json={"code_challenge": challenge, "redirect_uri": redirect},
    )
    assert r.status_code == 400


def test_approving_a_desktop_needs_the_csrf_token(world: World) -> None:
    _browser_session(world, "csrf@example.edu")
    _, challenge = _verifier()
    r = world.request(
        "POST",
        "/api/auth/desktop/authorize",
        json={"code_challenge": challenge, "redirect_uri": "http://127.0.0.1:5000/cb"},
    )
    assert r.status_code == 403


def test_the_catalog_matches_the_logged_tables() -> None:
    """Every table the triggers log either travels (with the same key) or
    is named as staying on the device in V1."""
    from src.backend.common.migrate import MIGRATIONS_DIR
    from src.backend.sync import tables

    sql = (MIGRATIONS_DIR / "postgres" / "036_baseline.sql").read_text(encoding="utf-8")
    logged = {
        t: tuple(k.strip().strip("'") for k in keys.split(","))
        for t, keys in re.findall(
            r"ON (\w+)\nFOR EACH ROW EXECUTE FUNCTION stacks_log_change\(([^)]*)\)", sql
        )
    }
    logged["chunks"] = ("chunk_id",)  # migration 037
    assert set(logged) == set(tables.KEYS) | tables.DEVICE_ONLY_IN_V1
    for table, key in tables.KEYS.items():
        assert logged[table] == key, table


def test_rows_from_before_hub_logging_are_logged_once(world: World) -> None:
    """A hub that turns logging on with data already there logs every
    synced row once, so a desktop linking later still gets it all."""
    import psycopg
    from src.backend.editions.web.app import _enable_hub_log

    a, _, _ = _setup_pair(world)
    dsn = os.environ["STACKS_PG_DSN"]
    with psycopg.connect(dsn, autocommit=True) as conn:
        conn.execute("DELETE FROM app_settings WHERE key = 'sync.linked'")
    created = world.request(
        "POST", "/api/courses", a.token, json={"name": "Old web course"}
    )
    assert created.status_code == 201
    with psycopg.connect(dsn, autocommit=True) as conn:
        conn.execute("SELECT set_config('stacks.system', 'on', false)")
        assert conn.execute("SELECT COUNT(*) FROM change_log").fetchone()[0] == 0
    _enable_hub_log(dsn)
    _enable_hub_log(dsn)  # once only
    with psycopg.connect(dsn, autocommit=True) as conn:
        conn.execute("SELECT set_config('stacks.system', 'on', false)")
        logged = conn.execute(
            "SELECT COUNT(*) FROM change_log WHERE table_name = 'courses'"
        ).fetchone()[0]
    assert logged == 1
    _sync(world, a)
    assert [r["name"] for r in _rows(world, a, "SELECT name FROM courses")] == [
        "Old web course"
    ]
