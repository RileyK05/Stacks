"""Run the web edition locally: the API + the built web app on one origin,
plus the ingestion worker (DE-05). Development only.

    npm run build --workspace stacks-web      # once, and after frontend changes
    .venv/Scripts/python -m scripts.serve_web # http://127.0.0.1:8001

Needs `STACKS_PG_DSN` (in `.env`). Uploaded files go under `runs/web-data`
(never the desktop's data folder). Email is not sent: confirmation and
reset links are printed in this console. Model calls on Stacks credits need
`STACKS_PLATFORM_ANTHROPIC_KEY`; without it, answers say no model is
available, and an account's own key (Account page) still works.
"""

from __future__ import annotations

import argparse
import os
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DATA = ROOT / "runs" / "web-data"


def _dev_encryption_key() -> str:
    """A development-only key for own-key encryption, kept beside the dev
    data (gitignored `runs/`), so saved keys survive a restart."""
    from cryptography.fernet import Fernet

    path = DATA / "dev-key-encryption-key"
    if path.is_file():
        return path.read_text(encoding="utf-8").strip()
    DATA.mkdir(parents=True, exist_ok=True)
    key = Fernet.generate_key().decode()
    path.write_text(key, encoding="utf-8")
    return key


def main(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--port", type=int, default=8001)
    parser.add_argument("--no-worker", action="store_true")
    args = parser.parse_args(argv)

    from src.backend.common.config import get_settings

    if get_settings().app_env == "production":
        print("serve_web is for development; production runs the Procfile")
        return 2
    if not os.environ.get("STACKS_PG_DSN"):
        print("set STACKS_PG_DSN (in .env) to a development database")
        return 2
    os.environ.setdefault("APP_DATA_DIR", str(DATA))
    os.environ.setdefault("STACKS_COOKIE_SECURE", "0")  # plain http on localhost
    os.environ.setdefault("STACKS_KEY_ENCRYPTION_KEY", _dev_encryption_key())
    if not (ROOT / "apps" / "web" / "build" / "index.html").is_file():
        print("no web build yet: run `npm run build --workspace stacks-web` (API only)")

    worker = None
    if not args.no_worker:
        worker = subprocess.Popen(
            [sys.executable, "-m", "src.backend.editions.web.worker"], cwd=ROOT
        )
    try:
        import uvicorn

        print(f"Stacks web: http://127.0.0.1:{args.port}")
        uvicorn.run(
            "src.backend.editions.web.app:create_web_app",
            factory=True,
            host="127.0.0.1",
            port=args.port,
        )
    finally:
        if worker is not None:
            worker.terminate()
            worker.wait(timeout=10)
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
