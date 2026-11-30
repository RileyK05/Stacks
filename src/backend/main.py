"""The backend app: the JSON API mounted at `/api`.

The desktop shell (apps/desktop/src-tauri) ships the SPA itself and talks
to this app over 127.0.0.1 from its own webview origin, so CORS admits
exactly the Tauri origins (plus APP_CORS_ORIGINS in development, e.g. the
Vite dev server). CORS only decides which pages may read responses; the
per-launch app token (`api/deps.py`) is what actually guards the API.

What the app mounts, which auth gate guards it, and which background
services run beside it come from the active edition (`src/backend/ports`,
`editions/desktop` by default). The desktop lifespan also serves the Office
add-in (pane + `/office` bridge) over HTTPS once the user connects Office.
"""

from __future__ import annotations

import asyncio
import logging
import os
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager, suppress

from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from src.backend import ports
from src.backend.common.body_limits import install_body_limits
from src.backend.common.config import get_settings
from src.backend.common.secrets import CredentialStoreUnavailableError
from src.backend.office_addin.app import create_office, create_office_host
from src.backend.ports.edition import Edition
from src.backend.version import APP_NAME, __version__

logger = logging.getLogger(__name__)

# The webview origin of a bundled Tauri app: WebView2 (Windows) serves it
# from http://tauri.localhost, WebKit (macOS, Linux) from tauri://localhost.
TAURI_ORIGINS = (
    "http://tauri.localhost",
    "https://tauri.localhost",
    "tauri://localhost",
)


def create_api(edition: Edition | None = None) -> FastAPI:
    """The JSON API (mounted at /api). Tests drive this app directly."""
    edition = edition or ports.active()
    production = get_settings().app_env == "production"
    api = FastAPI(
        title=APP_NAME,
        version=__version__,
        dependencies=edition.request_dependencies(),
        docs_url=None,
        redoc_url=None,
        openapi_url=None,
    )
    # The auto-generated /openapi.json route would bypass the app-level
    # token dependency (Starlette adds it outside the router), so the dev
    # build serves the same schema behind require_app_token instead; the
    # production build publishes no schema (tests/test_app.py).
    if not production:

        @api.get("/openapi.json", include_in_schema=False)
        def openapi_schema() -> JSONResponse:
            return JSONResponse(api.openapi())

    install_body_limits(api)

    @api.exception_handler(CredentialStoreUnavailableError)
    async def credential_failure(
        request: Request, err: CredentialStoreUnavailableError
    ) -> JSONResponse:
        return JSONResponse(status_code=503, content={"detail": str(err)})

    for router in edition.routers():
        api.include_router(router)

    @api.get("/health")
    def health() -> dict[str, str]:
        return {"status": "ok", "version": __version__}

    return api


@asynccontextmanager
async def _lifespan(app: FastAPI) -> AsyncIterator[None]:
    del app
    edition = ports.active()
    for step in edition.startup:
        await asyncio.to_thread(step)
    stop = asyncio.Event()
    tasks = [asyncio.create_task(service(stop)) for service in edition.jobs.services()]
    for task in tasks:
        task.add_done_callback(_report_service_failure)
    try:
        yield
    finally:
        for step in edition.shutdown:
            await asyncio.to_thread(step)
        stop.set()
        for task in tasks:
            task.cancel()
            with suppress(asyncio.CancelledError):
                try:
                    await task
                except Exception:
                    logger.exception("background service failed during shutdown")


def _report_service_failure(task: asyncio.Task[None]) -> None:
    if not task.cancelled() and (error := task.exception()) is not None:
        logger.error(
            "background service failed",
            exc_info=(type(error), error, error.__traceback__),
        )


def cors_origins() -> list[str]:
    extra = os.getenv("APP_CORS_ORIGINS", "")
    return [*TAURI_ORIGINS, *(o.strip() for o in extra.split(",") if o.strip())]


__all__ = ["create_api", "create_app", "create_office", "create_office_host"]


def create_app() -> FastAPI:
    app = FastAPI(lifespan=_lifespan, docs_url=None, redoc_url=None, openapi_url=None)
    app.add_middleware(
        CORSMiddleware,
        allow_origins=cors_origins(),
        allow_methods=["*"],
        allow_headers=["*"],
        # A cross-origin webview can only read response headers listed here;
        # the source viewer needs the PDF page count (api/sources.py).
        expose_headers=["X-Page-Count", "Content-Disposition"],
        max_age=600,
    )
    # The browser returns here after approving a desktop sign-in (phase 7).
    # Outside /api: it carries no app token, only the sign-in's own state.
    from src.backend.editions.desktop.account_api import callback_router

    app.include_router(callback_router)
    app.mount("/api", create_api())
    return app


app = create_app()
