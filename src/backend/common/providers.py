"""Which model endpoint serves which task.

**Connections.** The user adds as many endpoints as they like — OpenAI,
Anthropic, OpenRouter, a custom server, their LM Studio — each a
*connection* made from a *preset* (a template in configs/models.toml) with
its own name, URL, default model and API key (in the OS keychain, stored
under the connection's id). The bundled local model is the built-in
`local` connection.

**Choices.** A choice is a connection + model. The user saves one per task
class in Settings; a chat can pin its own (the model picker), and
"Ask a bigger model" uses the BIGGER slot.

Task classes: INTERACTIVE (answers, artifacts — the user is waiting),
BACKGROUND (ingestion-time work, chat summaries), and BIGGER (the per-answer
"Ask a bigger model" button). A saved bigger-model choice wins. With none
saved, `LLM_BIGGER_BASE_URL` / `LLM_BIGGER_MODEL` / `LLM_BIGGER_API_KEY`
apply. It never falls back to the interactive model or to `LLM_BASE_URL`.
Resolution order for the first two:

1. the user's saved choice for the class;
2. for background only: the interactive choice;
3. development fallback: LLM_BASE_URL / LLM_API_KEY / LLM_MODEL from the
   environment or `.env`;
4. nothing — the generation seam fails closed (ProviderUnavailableError).

No provider is restricted by policy: a cloud preset carries a `disclosure`
flag so the UI can tell the user once that course excerpts leave the
machine. The choice is theirs.

A choice written as `ProviderChoice(preset="openai")` (the pre-connection
form, still accepted) means the connection whose id is the preset name,
created from that preset on first use — which is also how keys saved
before connections existed carry over: they were stored under the preset
name.
"""

from __future__ import annotations

import ipaddress
import json
import logging
import os
import re
from dataclasses import dataclass, field
from enum import StrEnum
from functools import cache
from pathlib import Path
from typing import Any, Literal
from urllib.parse import urlsplit

from pydantic import BaseModel, Field, model_validator
from src.backend import ports
from src.backend.common import secrets, settings_repo
from src.backend.common.config import PROJECT_ROOT, get_settings
from src.backend.common.db import Connection as DbConnection
from src.backend.common.db import connection as db_connection
from src.backend.common.queries import get
from src.backend.common.schemas.base import BACKGROUND_TASKS, KNOWN_GENERATION_TASKS
from src.backend.common.toml_cache import load_toml

DEFAULT_MODELS_PATH = PROJECT_ROOT / "configs" / "models.toml"
LOCAL = "local"
# The "Stacks account" preset: Stacks credits through the web proxy, with the
# signed-in account's short-lived token as the key (phase 7). The desktop
# edition registers where the server is and how to get a current token;
# without a signed-in account the preset resolves to nothing.
STACKS_ACCOUNT = "stacks_account"


@dataclass
class AccountHooks:
    base_url: Any = None  # () -> str | None
    token: Any = None  # () -> str | None


ACCOUNT = AccountHooks()
_CONNECTIONS_KEY = "provider.connections"
_SLUG = re.compile(r"[^a-z0-9]+")
CONNECTION_ID_MAX = 40
logger = logging.getLogger(__name__)


class TaskClass(StrEnum):
    INTERACTIVE = "interactive"
    BACKGROUND = "background"
    BIGGER = "bigger"


def task_class(task: str) -> TaskClass:
    if task not in KNOWN_GENERATION_TASKS:
        raise ValueError(f"unknown generation task: {task}")
    return TaskClass.BACKGROUND if task in BACKGROUND_TASKS else TaskClass.INTERACTIVE


class ProviderPreset(BaseModel):
    name: str
    label: str
    base_url: str
    default_model: str
    requires_key: bool
    disclosure: bool
    # Optional key: some endpoints (custom servers) take one, some don't.
    accepts_key: bool = False
    # Development fallback: environment variables read, in order, when the
    # keychain holds no key for a connection made from this preset.
    key_env: tuple[str, ...] = ()


class GenerationDefaults(BaseModel):
    temperature: float = Field(ge=0.0, le=2.0)
    max_output_tokens: int = Field(ge=1)
    enable_thinking: bool
    request_timeout_seconds: float = Field(gt=0)
    answer_mode: Literal["plain", "quotes"] = "plain"


class ModelsConfig(BaseModel):
    models_config_version: str
    presets: dict[str, ProviderPreset]
    generation: GenerationDefaults


@cache
def _load_models_config(path: Path) -> ModelsConfig:
    raw = load_toml(path)
    return ModelsConfig(
        models_config_version=raw["version"]["models_config_version"],
        presets={
            name: ProviderPreset(name=name, **values)
            for name, values in raw["presets"].items()
        },
        generation=GenerationDefaults(**raw["generation"]),
    )


def load_models_config(path: Path = DEFAULT_MODELS_PATH) -> ModelsConfig:
    return _load_models_config(path)


class Connection(BaseModel):
    """One endpoint the user has set up. `base_url` / `default_model`
    override the preset's; the API key lives in the keychain under `id`."""

    id: str = Field(min_length=1, max_length=CONNECTION_ID_MAX)
    preset: str
    name: str = Field(min_length=1, max_length=80)
    base_url: str | None = None
    default_model: str | None = None


class ProviderChoice(BaseModel):
    """A connection + model. `model` None means the connection's default.
    `preset` / `base_url` are the pre-connection form (see module doc)."""

    connection: str | None = None
    model: str | None = None
    preset: str | None = None
    base_url: str | None = None

    @model_validator(mode="after")
    def _names_an_endpoint(self) -> ProviderChoice:
        if not self.connection and not self.preset:
            raise ValueError("a choice names a connection")
        return self

    @property
    def connection_id(self) -> str:
        return self.connection or self.preset or ""


@dataclass(frozen=True)
class ResolvedProvider:
    """A concrete endpoint the generation seam can call. `name` is the
    preset (what kind of endpoint); `connection` is which one."""

    name: str
    base_url: str
    model: str
    api_key: str | None
    is_local: bool
    # Which connection this came from and its display name: descriptive,
    # not part of what is called, so not part of equality.
    connection: str = field(default="", compare=False)
    label: str = field(default="", compare=False)


class UnknownConnectionError(ValueError):
    pass


# --- connections -------------------------------------------------------


def _preset(name: str) -> ProviderPreset:
    preset = load_models_config().presets.get(name)
    if preset is None:
        raise UnknownConnectionError(f"unknown provider preset: {name}")
    return preset


def _builtin_local() -> Connection:
    return Connection(id=LOCAL, preset=LOCAL, name=_preset(LOCAL).label)


def _saved_connections(conn: DbConnection | None = None) -> list[Connection]:
    if conn is None:
        raw: Any = settings_repo.get_setting(_CONNECTIONS_KEY) or []
    else:
        row = conn.execute(
            get("settings", "get_setting"), {"key": _CONNECTIONS_KEY}
        ).fetchone()
        raw = row["value"] if row else []
    return [Connection.model_validate(item) for item in raw]


def _store_connections(connections: list[Connection], conn: DbConnection) -> None:
    conn.execute(
        get("settings", "put_setting"),
        {
            "key": _CONNECTIONS_KEY,
            "value": json.dumps([c.model_dump() for c in connections if c.id != LOCAL]),
        },
    )


def list_connections() -> list[Connection]:
    """The built-in local connection first, then the user's, in the order
    they were added."""
    return [_builtin_local(), *(c for c in _saved_connections() if c.id != LOCAL)]


def get_connection(connection_id: str) -> Connection | None:
    return next((c for c in list_connections() if c.id == connection_id), None)


def _slug(text: str) -> str:
    return _SLUG.sub("-", text.lower()).strip("-")[:CONNECTION_ID_MAX] or "connection"


def add_connection(
    preset: str,
    *,
    name: str | None = None,
    base_url: str | None = None,
    default_model: str | None = None,
    connection_id: str | None = None,
    api_key: str | None = None,
) -> Connection:
    template = _preset(preset)
    if preset == LOCAL:
        raise ValueError("the local model is built in")
    with db_connection() as conn:
        conn.execute("BEGIN IMMEDIATE")
        saved = _saved_connections(conn)
        existing = {LOCAL, *(c.id for c in saved)}
        base = connection_id or _slug(name or template.name)
        candidate, counter = base, 2
        while candidate in existing:
            suffix = f"-{counter}"
            candidate = f"{base[: CONNECTION_ID_MAX - len(suffix)]}{suffix}"
            counter += 1
        connection = Connection(
            id=candidate,
            preset=preset,
            name=(name or template.label).strip(),
            base_url=(base_url or "").strip() or None,
            default_model=(default_model or "").strip() or None,
        )
        previous_key = (
            ports.secrets().get(connection.id) if api_key is not None else None
        )
        try:
            if api_key is not None:
                ports.secrets().set(connection.id, api_key)
            _store_connections([*saved, connection], conn)
            conn.commit()
        except Exception:
            if api_key is not None:
                try:
                    if previous_key is None:
                        ports.secrets().delete(connection.id)
                    else:
                        ports.secrets().set(connection.id, previous_key)
                except secrets.CredentialStoreUnavailableError:
                    logger.exception(
                        "could not remove the key of an unsaved connection"
                    )
            raise
    return connection


def update_connection(
    connection_id: str,
    *,
    name: str | None = None,
    base_url: str | None = None,
    default_model: str | None = None,
) -> Connection:
    if connection_id == LOCAL:
        raise ValueError("the local model is built in")
    with db_connection() as conn:
        conn.execute("BEGIN IMMEDIATE")
        saved = _saved_connections(conn)
        for index, current in enumerate(saved):
            if current.id == connection_id:
                updated = Connection.model_validate(
                    {
                        **current.model_dump(),
                        "name": (name if name is not None else current.name).strip(),
                        "base_url": (
                            (base_url.strip() or None)
                            if base_url is not None
                            else current.base_url
                        ),
                        "default_model": (
                            (default_model.strip() or None)
                            if default_model is not None
                            else current.default_model
                        ),
                    }
                )
                saved[index] = updated
                _store_connections(saved, conn)
                conn.commit()
                return updated
    raise UnknownConnectionError(f"unknown connection: {connection_id}")


def remove_connection(connection_id: str) -> None:
    """Delete a connection, its key, and every saved choice that used it."""
    if connection_id == LOCAL:
        raise ValueError("the local model is built in")
    with db_connection() as conn:
        conn.execute("BEGIN IMMEDIATE")
        saved = _saved_connections(conn)
        if not any(c.id == connection_id for c in saved):
            raise UnknownConnectionError(f"unknown connection: {connection_id}")
        _store_connections([c for c in saved if c.id != connection_id], conn)
        for cls in TaskClass:
            row = conn.execute(
                get("settings", "get_setting"), {"key": _setting_key(cls)}
            ).fetchone()
            if (
                row
                and ProviderChoice.model_validate(row["value"]).connection_id
                == connection_id
            ):
                conn.execute(
                    get("settings", "delete_setting"), {"key": _setting_key(cls)}
                )
        previous_key = ports.secrets().get(connection_id)
        try:
            ports.secrets().delete(connection_id)
            conn.commit()
        except Exception:
            if previous_key is not None:
                try:
                    ports.secrets().set(connection_id, previous_key)
                except secrets.CredentialStoreUnavailableError:
                    logger.exception(
                        "could not restore a connection key after rollback"
                    )
            raise


def api_key_for(connection: Connection) -> str | None:
    """The connection's key: the keychain entry, else the preset's
    development environment variables (`key_env`)."""
    if connection.preset == STACKS_ACCOUNT:
        return ACCOUNT.token() if ACCOUNT.token else None
    stored = ports.secrets().get(connection.id)
    if stored:
        return stored
    preset = load_models_config().presets.get(connection.preset)
    for name in preset.key_env if preset else ():
        value = os.environ.get(name, "").strip()
        if value:
            return value
    return None


def has_key(connection: Connection) -> bool:
    return bool(api_key_for(connection))


def _ensure_connection(choice: ProviderChoice) -> Connection:
    """The connection a choice names, creating it from a preset for the
    pre-connection form."""
    found = get_connection(choice.connection_id)
    if found is not None:
        return found
    if choice.connection is None and choice.preset is not None:
        _preset(choice.preset)
        return add_connection(
            choice.preset, base_url=choice.base_url, connection_id=choice.preset
        )
    raise UnknownConnectionError(f"unknown connection: {choice.connection_id}")


# --- choices -----------------------------------------------------------


def _setting_key(cls: TaskClass) -> str:
    return f"provider.{cls.value}"


def saved_choice(cls: TaskClass) -> ProviderChoice | None:
    raw: Any = settings_repo.get_setting(_setting_key(cls))
    return ProviderChoice.model_validate(raw) if raw else None


def save_choice(cls: TaskClass, choice: ProviderChoice) -> None:
    connection = _ensure_connection(choice)
    normalised = ProviderChoice(connection=connection.id, model=choice.model or None)
    settings_repo.put_setting(
        _setting_key(cls), normalised.model_dump(exclude_none=True)
    )


def clear_choice(cls: TaskClass) -> None:
    settings_repo.delete_setting(_setting_key(cls))


def resolve_choice(choice: ProviderChoice) -> ResolvedProvider | None:
    """The endpoint a choice names, or None when it is incomplete (no URL,
    no model, or a required key missing)."""
    connection = get_connection(choice.connection_id)
    if connection is None:
        if choice.connection is not None or choice.preset is None:
            return None
        preset_config = load_models_config().presets.get(choice.preset)
        if preset_config is None:
            return None
        connection = Connection(
            id=choice.preset, preset=choice.preset, name=preset_config.label
        )
    preset = load_models_config().presets.get(connection.preset)
    if preset is None:
        return None
    base_url = choice.base_url or connection.base_url or preset.base_url
    if preset.name == STACKS_ACCOUNT:
        base_url = ACCOUNT.base_url() if ACCOUNT.base_url else ""
    model = choice.model or connection.default_model or preset.default_model
    if not base_url or not model:
        return None
    wants_key = preset.requires_key or preset.accepts_key
    api_key = api_key_for(connection) if wants_key else None
    if preset.requires_key and not api_key:
        return None
    return ResolvedProvider(
        name=preset.name,
        base_url=base_url,
        model=model,
        api_key=api_key,
        is_local=preset.name == LOCAL,
        connection=connection.id,
        label=connection.name,
    )


def _is_loopback(base_url: str) -> bool:
    host = urlsplit(base_url).hostname or ""
    if host.casefold() == "localhost":
        return True
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


def _from_environment() -> ResolvedProvider | None:
    settings = get_settings()
    if not settings.llm_base_url or not settings.llm_model:
        return None
    return ResolvedProvider(
        name="environment",
        base_url=settings.llm_base_url,
        model=settings.llm_model,
        api_key=settings.llm_api_key or None,
        is_local=_is_loopback(settings.llm_base_url),
        connection="environment",
        label="Development endpoint",
    )


def _from_bigger_environment() -> ResolvedProvider | None:
    """Development-only bigger model. Never a fallback for a saved choice."""
    settings = get_settings()
    if not settings.llm_bigger_base_url or not settings.llm_bigger_model:
        return None
    return ResolvedProvider(
        name="environment",
        base_url=settings.llm_bigger_base_url,
        model=settings.llm_bigger_model,
        api_key=settings.llm_bigger_api_key or None,
        is_local=_is_loopback(settings.llm_bigger_base_url),
        connection="environment",
        label="Development endpoint",
    )


def resolve(cls: TaskClass) -> ResolvedProvider | None:
    """The endpoint for a task class, or None when nothing is configured."""
    choice = saved_choice(cls)
    if cls == TaskClass.BIGGER:
        if choice is not None:
            return resolve_choice(choice)
        return _from_bigger_environment()
    if choice is None and cls == TaskClass.BACKGROUND:
        choice = saved_choice(TaskClass.INTERACTIVE)
    if choice is not None:
        # A saved choice is an explicit user decision. If it is incomplete
        # (for example its key was removed), do not silently send course
        # content to the development environment endpoint instead.
        return resolve_choice(choice)
    return _from_environment()
