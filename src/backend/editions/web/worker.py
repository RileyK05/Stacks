"""The web edition's worker process: ingestion from the Postgres-backed queue.

    STACKS_PG_DSN=... .venv/Scripts/python -m src.backend.editions.web.worker

It polls `pending_ingestion` (the same queue the desktop's in-process
worker uses). Claiming spans every account (the system scope); each source
is then indexed as its owner, so row-level security applies to the job
(`ingest/worker.process_batch`). Uploads in the API process never parse
files themselves (security rule 9).
"""

from __future__ import annotations

import asyncio
import logging
import signal

from src.backend import ports
from src.backend.editions.web import logs
from src.backend.editions.web.config import database_dsn, require_production_config
from src.backend.editions.web.postgres import migrate_postgres

logger = logging.getLogger(__name__)


async def run(stop: asyncio.Event) -> None:
    """Ingestion, plus maintenance: purging trashed courses past their
    retention frees cloud storage, which costs money."""
    from src.backend.common import maintenance
    from src.backend.ingest import worker

    await asyncio.gather(worker.run_forever(stop), maintenance.run_forever(stop))


def main() -> None:
    from src.backend.editions.web.app import web_edition

    require_production_config()
    logs.install()
    logging.basicConfig(level=logging.INFO)
    dsn = database_dsn()
    if dsn is None:
        raise SystemExit("set STACKS_PG_DSN to run the web worker")
    migrate_postgres(dsn)
    ports.use_edition(web_edition(dsn))
    stop = asyncio.Event()

    async def runner() -> None:
        loop = asyncio.get_running_loop()
        for sig in (signal.SIGINT, signal.SIGTERM):
            try:
                loop.add_signal_handler(sig, stop.set)
            except NotImplementedError:  # Windows
                signal.signal(sig, lambda *_: stop.set())
        await run(stop)

    logger.info("web worker started")
    asyncio.run(runner())


if __name__ == "__main__":
    main()
