"""The active edition: one bundle of adapters plus what the app mounts.

An `Edition` is chosen once per process. The desktop edition is the default,
so code and tests that never call `use_edition` get exactly today's
behavior. Which routers exist is decided here, by construction: a router
an edition doesn't list is never mounted, so no flag can switch a
desktop-only feature on in the web app (security rule 8).
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

from fastapi import APIRouter, Request
from src.backend.ports.actor import Actor, EditionName, bind_for_request
from src.backend.ports.blobs import BlobStore
from src.backend.ports.costs import CostMeter
from src.backend.ports.database import Database
from src.backend.ports.jobs import JobRunner
from src.backend.ports.secrets import SecretStore
from starlette.concurrency import run_in_threadpool


@dataclass(frozen=True)
class Edition:
    name: EditionName
    database: Database
    secrets: SecretStore
    blobs: BlobStore
    jobs: JobRunner
    costs: CostMeter
    routers: Callable[[], list[APIRouter]]
    """Built on demand, so importing the ports never imports every router."""
    request_dependencies: Callable[[], list[Any]]
    """FastAPI dependencies on every API route (the edition's auth gate)."""
    current_actor: Callable[[Request | None], Actor]
    """Who a request acts for. Called by `bind_request_actor` with the
    request; it may raise an HTTPException (401) when nobody is signed in."""
    startup: list[Callable[[], None]] = field(default_factory=list)
    """Blocking steps run in order before the services start (migrations)."""
    shutdown: list[Callable[[], None]] = field(default_factory=list)
    """Blocking steps run after the services stop."""
    route_model: Callable[[str, Any, Any, bool], Any] | None = None
    """(task, task class, chat model choice, bigger) -> the endpoint to call,
    or None. Unset on desktop, where the user's Settings decide; the web
    edition routes by the account's tier (security rule 11)."""


_active: Edition | None = None


def use_edition(edition: Edition | None) -> None:
    """Install `edition` for this process (None restores the default)."""
    global _active
    _active = edition


def active() -> Edition:
    global _active
    if _active is None:
        from src.backend.editions.desktop import desktop_edition

        _active = desktop_edition()
    return _active


async def bind_request_actor(request: Request) -> None:
    """FastAPI dependency on every API route: resolve the active edition's
    actor for this request and bind it for the rest of the request. It is
    async on purpose: an async dependency runs in the request's own task, so
    the binding reaches the endpoint, including a sync endpoint run in the
    threadpool (which copies the task's context). A sync dependency would
    bind in a throwaway threadpool context instead."""
    actor = await run_in_threadpool(active().current_actor, request)
    bind_for_request(actor)


def database() -> Database:
    return active().database


def secrets() -> SecretStore:
    return active().secrets


def blobs() -> BlobStore:
    return active().blobs


def costs() -> CostMeter:
    return active().costs
