"""Serve the web app's static build at `/`, same origin as the API (DE-05).

`apps/web` builds to a static SPA (adapter-static, `fallback: index.html`).
A path that names a file in the build gets that file; any other path gets
`index.html`, and the client router takes over. `/api/...` never reaches
here: the API is mounted first, so an unknown API path stays a JSON 404.

Every response carries the browser hardening headers. The page's script
policy is a CSP `<meta>` that SvelteKit writes with hashes of its own
inline scripts (`kit.csp` in `apps/web/svelte.config.js`); a meta tag
can't say `frame-ancestors`, so the header here adds it.
"""

from __future__ import annotations

import os
from pathlib import Path

from fastapi import FastAPI
from starlette.requests import Request
from starlette.responses import FileResponse, Response
from starlette.types import ASGIApp, Message, Receive, Scope, Send

ROOT = Path(__file__).resolve().parents[4]
DEFAULT_DIST = ROOT / "apps" / "web" / "build"

HARDENING = {
    "Content-Security-Policy": (
        "frame-ancestors 'none'; base-uri 'self'; object-src 'none'"
    ),
    "X-Content-Type-Options": "nosniff",
    "Referrer-Policy": "same-origin",
    "X-Frame-Options": "DENY",
    "Cross-Origin-Opener-Policy": "same-origin",
    "Permissions-Policy": "camera=(), microphone=(), geolocation=()",
}


def web_dist() -> Path | None:
    """The build to serve: `STACKS_WEB_DIST`, else `apps/web/build`; None
    when there is no build (the API still runs)."""
    configured = os.environ.get("STACKS_WEB_DIST", "").strip()
    dist = Path(configured) if configured else DEFAULT_DIST
    return dist if (dist / "index.html").is_file() else None


class Hardening:
    """Adds `HARDENING` to every HTTP response that doesn't set its own."""

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        async def with_headers(message: Message) -> None:
            if message["type"] == "http.response.start":
                headers = list(message.get("headers", []))
                present = {name.lower() for name, _ in headers}
                for name, value in HARDENING.items():
                    key = name.lower().encode("latin-1")
                    if key not in present:
                        headers.append((key, value.encode("latin-1")))
                message["headers"] = headers
            await send(message)

        await self.app(scope, receive, with_headers)


def _cache(relative: str) -> str:
    # Hashed bundles never change under a name; the page shell always
    # revalidates so a deploy is picked up on the next load.
    if relative.startswith("_app/immutable/"):
        return "public, max-age=31536000, immutable"
    return "no-cache"


def mount_spa(app: FastAPI, dist: Path) -> None:
    root = dist.resolve()
    index = root / "index.html"

    @app.api_route("/{path:path}", methods=["GET", "HEAD"], include_in_schema=False)
    def spa(path: str, request: Request) -> Response:
        del request
        if path.startswith("api/") or path == "api":
            return Response(status_code=404)
        candidate = (root / path).resolve()
        # Only files inside the build: `..` or an absolute path falls back
        # to the page shell, never to a file elsewhere on disk.
        if path and candidate.is_relative_to(root) and candidate.is_file():
            relative = candidate.relative_to(root).as_posix()
            return FileResponse(candidate, headers={"Cache-Control": _cache(relative)})
        return FileResponse(index, headers={"Cache-Control": "no-cache"})
