"""The desktop edition: one local user, the OS keychain, one SQLite file and
the data folder, with every background service in-process.

Each adapter looks its implementation up at call time (`secrets.get_api_key`,
`storage.read_stored`, ...) rather than binding it at import, so behavior
and test doubles are exactly what they were before the ports existed.
"""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter
from src.backend.editions.desktop.adapters import (
    InProcessJobs,
    KeychainSecretStore,
    LocalBlobStore,
    LocalCostMeter,
    SQLiteDatabase,
    run_migrations,
    start_office_addin,
    stop_office_addin,
)
from src.backend.editions.desktop.identity import local_actor
from src.backend.ports.edition import Edition


def desktop_routers() -> list[APIRouter]:
    """Every router the desktop app mounts, in mount order."""
    from src.backend.api import (
        artifacts,
        assessments,
        assistant,
        backups,
        browser,
        calendar,
        canvas,
        companion,
        conversations,
        courses,
        data,
        discovery,
        flashcards,
        graph,
        learning,
        mind_maps,
        office_setup,
        probes,
        runtime,
        settings,
        sources,
        study,
        tutor,
    )
    from src.backend.editions.desktop import account_api

    return [
        courses.router,
        discovery.router,
        sources.router,
        assessments.router,
        canvas.router,
        tutor.router,
        conversations.router,
        assistant.router,
        artifacts.router,
        companion.router,
        settings.router,
        runtime.router,
        data.router,
        backups.router,
        learning.router,
        probes.router,
        study.router,
        flashcards.router,
        calendar.router,
        graph.router,
        mind_maps.router,
        office_setup.router,
        browser.router,
        account_api.router,
    ]


def _request_dependencies() -> list[Any]:
    from fastapi import Depends
    from src.backend.api.deps import require_app_token
    from src.backend.ports.edition import bind_request_actor

    # The token gate runs first: no actor is bound for a caller that isn't
    # this app's own webview.
    return [Depends(require_app_token), Depends(bind_request_actor)]


def desktop_edition() -> Edition:
    return Edition(
        name="desktop",
        database=SQLiteDatabase(),
        secrets=KeychainSecretStore(),
        blobs=LocalBlobStore(),
        jobs=InProcessJobs(),
        costs=LocalCostMeter(),
        routers=desktop_routers,
        request_dependencies=_request_dependencies,
        current_actor=local_actor,
        # Once the user connects Office, the add-in pane and /office bridge
        # are served over HTTPS on a fixed port beside the API.
        startup=[run_migrations, start_office_addin],
        shutdown=[stop_office_addin],
    )


__all__ = ["desktop_edition", "desktop_routers"]
