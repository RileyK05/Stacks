"""The desktop's account routes (desktop only, phase 7).

`router` is mounted under /api with the app token like every desktop route.
`callback_router` is mounted on the outer app at /auth/callback, without the
token: the browser lands there after approving a sign-in. It only completes
a sign-in this backend started (a random, single-use state), so a link from
anywhere else does nothing.
"""

from __future__ import annotations

import html
from typing import Any
from uuid import UUID

import httpx
from fastapi import APIRouter, HTTPException, Request, status
from fastapi.responses import HTMLResponse
from pydantic import BaseModel
from src.backend.api.deps import require_course
from src.backend.common.db import connection
from src.backend.editions.desktop import account
from src.backend.sync import client, linking

router = APIRouter(prefix="/account", tags=["account"])
callback_router = APIRouter()


class CourseSync(BaseModel):
    course_id: str
    name: str
    cloud: bool
    local_only_reason: str | None = None


class AccountStatus(BaseModel):
    signed_in: bool
    email: str | None = None
    server: str
    offered: bool = False
    courses: list[CourseSync] = []
    last_sync_at: float | None = None
    last_sync_error: str | None = None


class SignInStart(BaseModel):
    url: str


class CloudToggle(BaseModel):
    cloud: bool


class SyncReport(BaseModel):
    pushed: int
    pulled: int
    local_only: dict[str, str]


@router.get("", response_model=AccountStatus)
def status_view() -> AccountStatus:
    linked = account.linked()
    last = account.last_sync()
    if linked is None:
        return AccountStatus(signed_in=False, server=account.server_url())
    with connection() as conn:
        cloud = set(linking.setting(conn, linking.COURSES, []))
        local_only = dict(linking.setting(conn, linking.LOCAL_ONLY, {}))
        offered = bool(linking.setting(conn, linking.OFFERED, False))
        rows = conn.execute(
            "SELECT course_id, name FROM courses WHERE deleted_at IS NULL ORDER BY name"
        ).fetchall()
    return AccountStatus(
        signed_in=True,
        email=linked.get("email"),
        server=account.server_url(),
        offered=offered,
        courses=[
            CourseSync(
                course_id=str(row["course_id"]),
                name=row["name"],
                cloud=str(row["course_id"]) in cloud,
                local_only_reason=local_only.get(str(row["course_id"])),
            )
            for row in rows
        ],
        last_sync_at=last.get("at"),
        last_sync_error=last.get("error"),
    )


@router.post("/sign-in", response_model=SignInStart)
def sign_in(request: Request) -> SignInStart:
    """The web page to open in the user's browser."""
    origin = f"{request.url.scheme}://{request.url.netloc}"
    return SignInStart(url=account.start_sign_in(origin))


@router.post("/sign-out", status_code=status.HTTP_204_NO_CONTENT)
def sign_out() -> None:
    account.sign_out()


@router.put("/courses/{course_id}", status_code=status.HTTP_204_NO_CONTENT)
def set_course(course_id: UUID, payload: CloudToggle) -> None:
    # Owner-checked first: another owner's course is "not found" (rule 6).
    require_course(course_id)
    if account.linked() is None:
        raise HTTPException(status.HTTP_409_CONFLICT, "sign in to sync courses")
    with connection() as conn:
        conn.execute("BEGIN IMMEDIATE")
        linking.set_course(conn, str(course_id), payload.cloud)
        conn.commit()


@router.post("/offered", status_code=status.HTTP_204_NO_CONTENT)
def mark_offered() -> None:
    """The first-sign-in course choice was shown (DE-04: offered once)."""
    with connection() as conn:
        linking.put(conn, linking.OFFERED, True)
        conn.commit()


@router.post("/sync", response_model=SyncReport)
def sync() -> dict[str, Any]:
    if account.linked() is None:
        raise HTTPException(status.HTTP_409_CONFLICT, "sign in to sync")
    try:
        report = account.sync_now()
    except client.SyncHttpError as err:
        raise HTTPException(
            status.HTTP_502_BAD_GATEWAY, f"sync failed: {err.detail}"
        ) from err
    except httpx.HTTPError as err:
        raise HTTPException(
            status.HTTP_502_BAD_GATEWAY, "can't reach the Stacks server right now"
        ) from err
    return {
        "pushed": report.pushed,
        "pulled": report.pulled,
        "local_only": report.local_only,
    }


_PAGE = """<!doctype html><html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Stacks</title>
<style>body{{font:15px/1.5 system-ui,sans-serif;display:flex;min-height:100vh;
align-items:center;justify-content:center;margin:0;background:#f8f6f2;color:#2b2926}}
main{{max-width:26rem;padding:2rem;text-align:center}}h1{{font-size:1.3rem}}</style>
</head><body><main><h1>{title}</h1><p>{message}</p></main></body></html>"""


@callback_router.get("/auth/callback", include_in_schema=False)
def callback(code: str = "", state: str = "") -> HTMLResponse:
    headers = {
        "Content-Security-Policy": "default-src 'none'; style-src 'unsafe-inline'",
        "Referrer-Policy": "no-referrer",
        "Cache-Control": "no-store",
    }
    if not code or not state:
        return HTMLResponse(
            _PAGE.format(
                title="Nothing to do here", message="Start signing in from Stacks."
            ),
            status_code=400,
            headers=headers,
        )
    try:
        email = account.finish_sign_in(code, state)
    except (account.AccountError, httpx.HTTPError, ValueError) as err:
        message = (
            str(err)
            if isinstance(err, account.AccountError | ValueError)
            else ("Stacks couldn't reach the server. Try again.")
        )
        return HTMLResponse(
            _PAGE.format(title="Sign-in didn't finish", message=html.escape(message)),
            status_code=400,
            headers=headers,
        )
    return HTMLResponse(
        _PAGE.format(
            title="Signed in",
            message=f"Stacks is signed in as {html.escape(email)}."
            " You can close this tab.",
        ),
        headers=headers,
    )
