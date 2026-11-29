from __future__ import annotations

import os
import shutil
import tempfile
from collections.abc import Iterator
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

# The developer's .env must never leak into the suite: get_settings()
# only loads .env keys that are ABSENT from the environment, so pinning
# these here (before any settings read) keeps a configured LLM key or a
# real data directory out of every test.
for _name in (
    "LLM_API_KEY",
    "LLM_BASE_URL",
    "LLM_MODEL",
    "LLM_BIGGER_API_KEY",
    "LLM_BIGGER_BASE_URL",
    "LLM_BIGGER_MODEL",
    "APP_API_TOKEN",
    # Development key fallbacks (configs/models.toml key_env).
    "ANTHROPIC_API_KEY",
    "ANT_KEY",
    "OLLAMA_API_KEY",
    "OLLAMA_KEY",
):
    os.environ[_name] = ""
os.environ["APP_ENV"] = "test"


@pytest.fixture(autouse=True)
def _no_developer_dotenv(monkeypatch: pytest.MonkeyPatch) -> None:
    from src.backend.common import config

    monkeypatch.setattr(config, "_load_dotenv", lambda path: None)


def pytest_configure(config: pytest.Config) -> None:
    """A unique basetemp per process (T-30).

    Pinning one repo-relative directory in pyproject.toml made two
    concurrent runs (CI shards, or a local run beside CI) share scratch
    files. When the caller did not pass --basetemp, derive a per-process
    directory under the OS temp root instead."""
    if config.option.basetemp is None:
        config.option.basetemp = str(
            Path(tempfile.gettempdir()) / f"stacks-pytest-{os.getpid()}"
        )


def pytest_sessionfinish(session: pytest.Session, exitstatus: int) -> None:
    """A passing run leaves no scratch files behind; a failing one keeps
    them (the unique --basetemp) so the failure can be inspected."""
    basetemp = session.config.option.basetemp
    if exitstatus == 0 and basetemp:
        shutil.rmtree(basetemp, ignore_errors=True)


@pytest.fixture(scope="session")
def _migrated_template(tmp_path_factory: pytest.TempPathFactory) -> Path:
    """One fully migrated database per test session. Running all 24
    migrations for every test was ~50 ms each, half the suite's time."""
    from src.backend.common.migrate import migrate

    template = tmp_path_factory.mktemp("template") / "template.db"
    migrate(template)
    return template


@pytest.fixture(autouse=True)
def _isolated_data_dir(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, _migrated_template: Path
) -> Iterator[Path]:
    """Every test gets its own freshly migrated SQLite file (a copy of the
    session's template) and upload directory, so no test can see another's
    rows."""
    data_dir = tmp_path / "app-data"
    data_dir.mkdir(parents=True)
    monkeypatch.setenv("APP_DATA_DIR", str(data_dir))
    monkeypatch.setenv("DATABASE_PATH", str(data_dir / "test.db"))
    monkeypatch.setenv("STORAGE_ROOT", str(data_dir / "raw"))
    monkeypatch.setenv("APP_EXPORT_DIR", str(tmp_path / "exports"))
    shutil.copyfile(_migrated_template, data_dir / "test.db")
    yield data_dir


@pytest.fixture
def client() -> TestClient:
    """The API app (what the desktop shell mounts at /api)."""
    from src.backend.main import create_api

    return TestClient(create_api())


def _test_pg_dsn() -> str | None:
    """The Postgres test database (phase 3): STACKS_TEST_PG_DSN from the
    environment, else from the repo's .env. Only this key is read from .env;
    the rest of it stays out of the suite (see _no_developer_dotenv)."""
    dsn = os.environ.get("STACKS_TEST_PG_DSN", "").strip()
    if dsn:
        return dsn
    env_file = Path(__file__).resolve().parent.parent / ".env"
    if env_file.is_file():
        for line in env_file.read_text(encoding="utf-8").splitlines():
            if line.startswith("STACKS_TEST_PG_DSN="):
                return line.split("=", 1)[1].strip() or None
    return None


PG_DSN = _test_pg_dsn()
needs_postgres = pytest.mark.skipif(
    PG_DSN is None, reason="no STACKS_TEST_PG_DSN: the Postgres half is skipped"
)


@pytest.fixture(scope="session")
def _pg_schema() -> str:
    """A freshly built Postgres schema, once per session: the test role owns
    its database, so it can drop and recreate `public`."""
    import psycopg
    from src.backend.editions.web.postgres import migrate_postgres

    assert PG_DSN is not None
    with psycopg.connect(PG_DSN, autocommit=True) as conn:
        conn.execute("DROP SCHEMA IF EXISTS public CASCADE")
        conn.execute("CREATE SCHEMA public")
    migrate_postgres(PG_DSN)
    return PG_DSN


def _reset_postgres(dsn: str, owner: str) -> None:
    """Empty every table (TRUNCATE isn't subject to row-level security) and
    give the database its identity rows, like a fresh SQLite template."""
    import json
    import uuid

    import psycopg

    with psycopg.connect(dsn, autocommit=True) as conn:
        tables = [
            row[0]
            for row in conn.execute(
                "SELECT tablename FROM pg_tables WHERE schemaname = 'public'"
                " AND tablename <> 'schema_migrations'"
            )
        ]
        conn.execute("TRUNCATE " + ", ".join(tables) + " RESTART IDENTITY CASCADE")
        conn.execute(
            "INSERT INTO app_settings (key, value) VALUES"
            " ('identity.local_owner_id', %s), ('identity.device_id', %s)",
            (json.dumps(owner), json.dumps(str(uuid.uuid4()))),
        )


@pytest.fixture(params=["sqlite", pytest.param("postgres", marks=needs_postgres)])
def dialect(request: pytest.FixtureRequest) -> Iterator[str]:
    """Run a test on both dialects (phase 3). A module opts in with
    `pytestmark = pytest.mark.usefixtures("dialect")`. On Postgres the
    desktop edition runs with the web edition's database adapter, and the
    test's own repository calls act for the database's local owner (requests
    bind their actor themselves)."""
    if request.param == "sqlite":
        yield "sqlite"
        return
    if request.node.get_closest_marker("sqlite_only"):
        pytest.skip("exercises SQLite itself (its file, migrations or pragmas)")
    import uuid
    from dataclasses import replace

    from src.backend import ports
    from src.backend.common import db
    from src.backend.editions.desktop import desktop_edition
    from src.backend.editions.web.postgres import PostgresDatabase
    from src.backend.ports.actor import Actor, bind

    dsn = request.getfixturevalue("_pg_schema")
    owner = str(uuid.uuid4())
    _reset_postgres(dsn, owner)
    ports.use_edition(replace(desktop_edition(), database=PostgresDatabase(dsn)))
    db.remember_local_owner(owner)
    try:
        with bind(
            Actor(
                owner_id=uuid.UUID(owner),
                edition="desktop",
                authenticated_by="app_token",
            )
        ):
            yield "postgres"
    finally:
        ports.use_edition(None)
        db.forget_local_owner()


@pytest.fixture(autouse=True)
def _encoders_on_cpu(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    """No test opens an encoder on this machine's GPU. Device selection is
    tested with fakes in test_accelerators.py."""
    from src.backend.common import accelerators

    monkeypatch.setattr(accelerators, "candidates", lambda **_: [])
    accelerators.reset_for_tests()
    yield
    accelerators.reset_for_tests()


@pytest.fixture(autouse=True)
def _no_boundary_model_download(monkeypatch: pytest.MonkeyPatch) -> None:
    """The optional boundary screen would download a model on first use.
    Tests that exercise it install their own fake; every other test keeps
    the full-comparison path and never touches the network."""
    from src.backend.common import provider

    def unavailable(texts):
        raise provider.ProviderUnavailableError("boundary screen disabled in tests")

    monkeypatch.setattr(provider, "embed_boundary_texts", unavailable)


@pytest.fixture(autouse=True)
def _fresh_prompt_cache_history() -> Iterator[None]:
    from src.backend.common import prompt_cache

    prompt_cache.reset()
    yield
    prompt_cache.reset()


@pytest.fixture(autouse=True)
def _no_capability_lookups(monkeypatch: pytest.MonkeyPatch) -> None:
    """Tests never ask a provider what a model can do."""
    from src.backend.common import model_capabilities

    monkeypatch.setattr(
        model_capabilities,
        "capabilities_for",
        lambda endpoint: model_capabilities.UNKNOWN,
    )


@pytest.fixture(autouse=True)
def _memory_keyring(monkeypatch: pytest.MonkeyPatch) -> Iterator[dict[str, str]]:
    """Tests never touch the OS credential store."""
    from src.backend.common import secrets

    store: dict[str, str] = {}
    monkeypatch.setattr(secrets, "get_api_key", lambda provider: store.get(provider))
    monkeypatch.setattr(
        secrets, "set_api_key", lambda provider, key: store.__setitem__(provider, key)
    )
    monkeypatch.setattr(
        secrets, "delete_api_key", lambda provider: store.pop(provider, None)
    )
    yield store


@pytest.fixture(autouse=True)
def _no_local_runtime(monkeypatch: pytest.MonkeyPatch) -> Iterator[list[str]]:
    """Tests never start llama-server or read other apps' model folders
    (LM Studio, the Hugging Face cache). Records which catalog models the
    generation seam asked to have running."""
    from src.backend.common import provider
    from src.backend.runtime import model_store

    started: list[str] = []
    monkeypatch.setattr(provider, "_ensure_local_runtime", started.append)
    monkeypatch.setattr(model_store, "_external_roots", lambda: [])
    yield started


@pytest.fixture(autouse=True)
def _fake_reranker(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    """No test downloads the cross-encoder. The stub scores by word
    overlap with the question, so ordering is deterministic and sensible."""
    from src.backend.common import provider

    def overlap(model_name, query, texts):
        words = set(query.lower().split())
        return [float(len(words & set(text.lower().split()))) for text in texts]

    monkeypatch.setattr(provider, "rerank_scores", overlap)
    yield


@pytest.fixture(autouse=True)
def _no_live_provider(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    """No test makes a live HTTP model call: the transport is stubbed
    fail-closed. Tests that need a working provider monkeypatch
    `_call_provider` themselves (and configure an endpoint)."""
    from src.backend.common import provider

    def _unavailable(task, endpoint, prompt, *, images=None, response_schema=None):
        raise provider.ProviderUnavailableError(
            f"no live provider in tests (task={task}, model={endpoint.model})"
        )

    monkeypatch.setattr(provider, "_call_provider", _unavailable)
    yield


@pytest.fixture(autouse=True)
def _no_live_model_hub(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    """No test asks Hugging Face about a model. Tests that add one stub
    `user_models._http_get` themselves."""
    from src.backend.runtime import user_models

    def _offline(url: str) -> object:
        raise AssertionError(f"a test tried to reach {url}")

    monkeypatch.setattr(user_models, "_http_get", _offline)
    yield


@pytest.fixture(autouse=True)
def _fake_embedding_backend(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    """No test loads the real embedding model (hundreds of MB, seconds per
    load). The stub's dimension matches the configured contract — the seam
    enforces the config's dimension per call, so the fake must satisfy it,
    not dodge it."""
    from src.backend.common import provider
    from src.backend.common.embeddings_config import load_embedding_policy

    class _FakeBackend:
        def __init__(self, dimension: int) -> None:
            self._dimension = dimension

        def get_embedding_dimension(self) -> int:
            return self._dimension

        def encode(
            self,
            texts,
            batch_size=32,
            normalize_embeddings=True,
            show_progress_bar=False,
        ):
            return [
                [1.0 / (len(text) or 1) for _ in range(self._dimension)]
                for text in texts
            ]

    policy = load_embedding_policy()
    monkeypatch.setattr(
        provider,
        "_EMBEDDING_BACKEND",
        provider._EmbedBackend(model=_FakeBackend(policy.dimension), policy=policy),
    )
    yield
    provider.reset_embedding_backend()


def configure_test_provider(
    monkeypatch: pytest.MonkeyPatch,
    reply: str | None = "stub answer",
    *,
    preset: str = "local",
) -> list[dict[str, object]]:
    """Point both task classes at `preset` and stub the transport to return
    `reply`. Returns the list of recorded calls for assertions."""
    from src.backend.common import provider, providers
    from src.backend.common.providers import ProviderChoice, TaskClass

    providers.save_choice(TaskClass.INTERACTIVE, ProviderChoice(preset=preset))
    calls: list[dict[str, object]] = []

    def _reply(task, endpoint, prompt, *, images=None, response_schema=None):
        calls.append(
            {"task": task, "endpoint": endpoint, "prompt": prompt, "images": images}
        )
        if reply is None:
            raise provider.ProviderUnavailableError("stubbed failure")
        return reply, 10, 5

    monkeypatch.setattr(provider, "_call_provider", _reply)
    return calls
