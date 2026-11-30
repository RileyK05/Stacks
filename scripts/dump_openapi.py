"""Write the API's OpenAPI spec to a file, for frontend type generation
without a running server:

    .venv/Scripts/python -m scripts.dump_openapi runs/openapi.json
    cd apps/desktop && OPENAPI_FILE=../../runs/openapi.json npm run gen:api

The web edition has two specs, the API at /api and sign-in at /api/auth:

    .venv/Scripts/python -m scripts.dump_openapi --edition web \
        runs/openapi-web.json runs/openapi-auth.json
    cd apps/web && npm run gen:api
"""

from __future__ import annotations

import json
import sys
from pathlib import Path


def _write(target: Path, spec: dict[str, object]) -> None:
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(json.dumps(spec, indent=2), encoding="utf-8")
    print(f"wrote {target}")


def main(argv: list[str]) -> int:
    if argv[:2] == ["--edition", "web"]:
        from fastapi import FastAPI
        from src.backend.editions.web import auth_api
        from src.backend.editions.web.app import web_edition
        from src.backend.main import create_api

        # Building the schema never connects: a placeholder DSN is enough.
        edition = web_edition("postgresql://schema-only")
        rest = argv[2:]
        api_target = Path(rest[0] if rest else "runs/openapi-web.json")
        auth_target = Path(rest[1] if len(rest) > 1 else "runs/openapi-auth.json")
        _write(api_target, create_api(edition).openapi())
        auth = FastAPI(title="Stacks sign-in")
        auth.include_router(auth_api.router)
        _write(auth_target, auth.openapi())
        return 0

    from src.backend.main import create_api

    _write(Path(argv[0] if argv else "runs/openapi.json"), create_api().openapi())
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
