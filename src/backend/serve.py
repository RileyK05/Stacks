"""The backend process the desktop shell runs (src/frontend/src-tauri).

    python -m src.backend.serve [--port N] [--watch-stdin]
    python -m src.backend.serve --activate <backup_id>

It binds 127.0.0.1 itself (port 0 by default, so the OS picks a free one)
and prints `STACKS_PORT=<port>` on stdout once it is listening; the shell
reads that line instead of guessing a free port and racing for it.

With `--watch-stdin` it runs until its stdin closes. The shell holds the
write end, so quitting the app — or the app crashing — closes it, and the
backend shuts down cleanly: its lifespan stops the model server and the
ingestion worker. The per-launch token (APP_API_TOKEN) and the data
directory (APP_DATA_DIR) arrive through the environment.

`--activate` is the one-shot activation path (B-14): it swaps a recovered
backup into the data folder and exits without serving. The shell runs it
only after the normal backend has stopped, so no writer is open during the
swap (src/backend/activation.py).
"""

from __future__ import annotations

import os

# Before anything imports numpy: OpenBLAS reserves a ~32 MB buffer for
# each thread it may use, about 230 MB on an 8-core laptop with nothing
# loaded. Its only work here is one-row vector scoring and the bounded
# graph-edge blocks, which one thread does in milliseconds; the encoders
# run on ONNX Runtime's own thread pool.
os.environ.setdefault("OPENBLAS_NUM_THREADS", "1")

import argparse
import logging
import logging.handlers
import socket
import sys
import threading
from pathlib import Path

import uvicorn
from src.backend.common.config import get_settings
from src.backend.main import create_app
from src.backend.version import __version__

_logger = logging.getLogger("stacks.serve")
PORT_ANNOUNCEMENT = "STACKS_PORT="


def _configure_logging() -> None:
    data_dir = Path(get_settings().data_dir)
    data_dir.mkdir(parents=True, exist_ok=True)
    # Rotated so a long-lived install keeps at most ~6 MB of log.
    handler = logging.handlers.RotatingFileHandler(
        data_dir / "backend.log",
        maxBytes=2 * 1024 * 1024,
        backupCount=2,
        encoding="utf-8",
    )
    logging.basicConfig(
        handlers=[handler],
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    )


def _bind(port: int) -> socket.socket:
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    sock.bind(("127.0.0.1", port))
    sock.listen(128)
    sock.set_inheritable(True)
    return sock


def _stop_when_stdin_closes(server: uvicorn.Server) -> None:
    def watch() -> None:
        stream = sys.stdin.buffer if sys.stdin else None
        if stream is not None:
            try:
                while stream.read(4096):
                    pass
            except (OSError, ValueError):
                pass
        _logger.info("stdin closed; shutting down")
        server.should_exit = True

    threading.Thread(target=watch, name="stdin-watch", daemon=True).start()


def _activate(backup_id: str) -> int:
    from src.backend.activation import ActivationError, activate_backup

    try:
        result = activate_backup(backup_id)
    except (ActivationError, ValueError, FileNotFoundError, OSError) as error:
        print(f"activation failed: {error}", file=sys.stderr)
        return 2
    print(f"ACTIVATED={result.data_dir}", flush=True)
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="stacks-backend")
    parser.add_argument("--port", type=int, default=0)
    parser.add_argument("--watch-stdin", action="store_true")
    parser.add_argument(
        "--activate",
        metavar="BACKUP_ID",
        help="swap a recovered backup into the data folder and exit (B-14)",
    )
    args = parser.parse_args(argv)

    os.environ.setdefault("APP_ENV", "production")
    if args.activate is not None:
        # Configure logging first so an activation failure is recorded.
        _configure_logging()
        return _activate(args.activate)
    _configure_logging()
    sock = _bind(args.port)
    port = sock.getsockname()[1]

    config = uvicorn.Config(create_app(), log_config=None, access_log=False)
    server = uvicorn.Server(config)
    if args.watch_stdin:
        _stop_when_stdin_closes(server)

    # uvicorn has no "listening" hook, but the socket is already bound and
    # listening: connections queue in the backlog until the app serves them.
    print(f"{PORT_ANNOUNCEMENT}{port}", flush=True)
    _logger.info("Stacks %s backend on port %s", __version__, port)
    server.run(sockets=[sock])
    _logger.info("stopped")
    return 0


if __name__ == "__main__":
    sys.exit(main())
