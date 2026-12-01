"""The web edition: its adapters, what it mounts, and the app.

    STACKS_PG_DSN=... .venv/Scripts/python -m uvicorn \
        src.backend.editions.web.app:create_web_app --factory

Layout: `/api/auth` (sign-in; no actor yet) and `/api` (every other route,
behind the CSRF guard and the signed-in actor). Phase 5b adds the web app's
static build at `/`. Desktop-only routers (Office, the browser companion,
the local runtime, local backups and data folders, device settings, Canvas
session sync, the desktop companion) are never imported here, so no flag can
mount them (security rule 8). The desktop's `.course` export has a web twin
that answers with a download (`data_api.py`). Ingestion runs in the worker process
(`editions/web/worker.py`), not here.
"""

from __future__ import annotations

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Any

from fastapi import APIRouter, Depends, FastAPI, HTTPException, Request, status
from fastapi.responses import JSONResponse
from pydantic import BaseModel
from src.backend import ports
from src.backend.editions.desktop.adapters import LocalBlobStore
from src.backend.editions.web import (
    auth_api,
    data_api,
    keys,
    logs,
    metering,
    proxy,
    spa,
    sync_api,
)
from src.backend.editions.web.config import (
    database_dsn,
    platform_key,
    require_production_config,
)
from src.backend.editions.web.identity import csrf_guard, web_actor
from src.backend.editions.web.postgres import PostgresDatabase, migrate_postgres
from src.backend.ports.edition import Edition, bind_request_actor
from src.backend.ports.jobs import Service


def shared_routers() -> list[APIRouter]:
    """The core's routers that make sense in a browser, in desktop order."""
    from src.backend.api import (
        artifacts,
        assessments,
        assistant,
        calendar,
        conversations,
        courses,
        discovery,
        flashcards,
        graph,
        learning,
        mind_maps,
        probes,
        sources,
        study,
        tutor,
    )

    return [
        courses.router,
        discovery.router,
        sources.router,
        assessments.router,
        tutor.router,
        conversations.router,
        assistant.router,
        artifacts.router,
        learning.router,
        probes.router,
        study.router,
        flashcards.router,
        calendar.router,
        graph.router,
        mind_maps.router,
    ]


account_router = APIRouter(prefix="/account", tags=["account"])


class Meter(BaseModel):
    spent: int
    budget: int


class StorageMeter(BaseModel):
    used: int
    budget: int


class AccountUsageView(BaseModel):
    """This week's Stacks-credit spend and cloud storage, against the tier."""

    tier: str
    email_verified: bool
    week_start: str
    tokens: Meter
    ingestion_tokens: Meter
    storage_bytes: StorageMeter


@account_router.get("/usage", response_model=AccountUsageView)
def account_usage() -> dict[str, Any]:
    return metering.usage_summary()


def web_routers() -> list[APIRouter]:
    return [
        *shared_routers(),
        account_router,
        data_api.router,
        keys.router,
        proxy.router,
        sync_api.router,
    ]


class PlatformSecrets:
    """Platform provider keys, from the environment only (rule 1). The web
    edition never writes secrets here; accounts' own keys live in
    `editions/web/keys.py`, encrypted."""

    def get(self, name: str) -> str | None:
        return platform_key(name)

    def set(self, name: str, value: str) -> None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "not available on web")

    def delete(self, name: str) -> None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "not available on web")


class WorkerJobs:
    """Ingestion runs in the worker process, which polls the queue; the API
    process runs no background services."""

    def wake(self) -> None:
        return None

    def services(self) -> list[Service]:
        return []


def web_edition(dsn: str) -> Edition:
    return Edition(
        name="web",
        database=PostgresDatabase(dsn),
        secrets=PlatformSecrets(),
        # The filesystem stand-in for object storage (DE-06, V1).
        blobs=LocalBlobStore(),
        jobs=WorkerJobs(),
        costs=metering.WebCostMeter(),
        routers=web_routers,
        request_dependencies=lambda: [Depends(csrf_guard), Depends(bind_request_actor)],
        current_actor=web_actor,
        startup=[lambda: _migrate(dsn)],
        route_model=metering.route_model,
    )


def _migrate(dsn: str) -> None:
    migrate_postgres(dsn)
    _enable_hub_log(dsn)


def _enable_hub_log(dsn: str) -> None:
    """The hub logs every change to synced tables, whoever makes it, so
    desktops can pull them (phase 7). The same triggers stay off on a
    desktop until it links.

    Rows written before logging was on aren't in the log, so the first time
    it turns on, every existing synced row is logged once as an insert (in
    the system scope: row-level security would hide other accounts' rows).
    """
    import psycopg
    from src.backend.sync import tables

    with psycopg.connect(dsn, autocommit=False) as conn:
        inserted = conn.execute(
            "INSERT INTO app_settings (key, value) VALUES ('sync.linked', '\"hub\"')"
            " ON CONFLICT (key) DO NOTHING"
        ).rowcount
        if inserted:
            conn.execute("SELECT set_config('stacks.system', 'on', true)")
            for table in tables.ORDER:
                keys = ", ".join(f'"{k}"' for k in tables.KEYS[table])
                conn.execute(
                    "INSERT INTO change_log"
                    " (table_name, row_key, op, owner_id, device_id)"
                    f" SELECT %s, jsonb_build_array({keys}), 'insert', owner_id,"
                    f" 'server' FROM \"{table}\"{tables.BACKFILL_ORDER.get(table, '')}",
                    (table,),
                )
        conn.commit()


def _storage_limit(request: Request, err: metering.StorageLimitError) -> JSONResponse:
    del request
    return JSONResponse(
        status_code=status.HTTP_413_CONTENT_TOO_LARGE, content={"detail": str(err)}
    )


def create_web_app() -> FastAPI:
    """The hosted app. Refuses to start in production with a missing or
    unsafe secret (rule 1)."""
    from src.backend.main import create_api

    require_production_config()
    logs.install()
    dsn = database_dsn()
    if dsn is None:
        raise RuntimeError("set STACKS_PG_DSN to run the web edition")
    edition = web_edition(dsn)
    ports.use_edition(edition)

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        del app
        for step in edition.startup:
            step()
        yield

    app = FastAPI(lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None)
    auth = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)
    auth.include_router(auth_api.router)
    api = create_api(edition)
    api.add_exception_handler(metering.StorageLimitError, _storage_limit)  # type: ignore[arg-type]
    app.mount("/api/auth", auth)
    app.mount("/api", api)
    dist = spa.web_dist()
    if dist is not None:
        spa.mount_spa(app, dist)
    app.add_middleware(spa.Hardening)
    return app
