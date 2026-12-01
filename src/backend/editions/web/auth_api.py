"""Sign-in routes for the web edition (mounted at /api/auth).

The browser gets HttpOnly cookies; a desktop (`client: "desktop"`) gets the
tokens in the body and keeps them in its OS keyring. Answers never reveal
whether an email has an account.
"""

from __future__ import annotations

import secrets
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException, Request, Response, status
from pydantic import BaseModel, Field
from src.backend.editions.web import accounts
from src.backend.editions.web.config import cookies_secure, load_auth, public_url
from src.backend.editions.web.identity import (
    ACCESS_COOKIE,
    CSRF_COOKIE,
    REFRESH_COOKIE,
    client_ip,
    csrf_guard,
    limit,
    web_actor,
)

router = APIRouter(tags=["auth"])


def _rate(request: Request) -> None:
    limit(request, "auth", load_auth().rate_limits.auth_per_minute, None)


class Credentials(BaseModel):
    email: str = Field(min_length=3, max_length=254)
    password: str = Field(min_length=1, max_length=1024)
    client: Literal["web", "desktop"] = "web"


class Registration(BaseModel):
    email: str = Field(min_length=3, max_length=254)
    password: str = Field(min_length=1, max_length=1024)


class TokenIn(BaseModel):
    token: str = Field(min_length=10, max_length=200)


class NewPassword(BaseModel):
    token: str = Field(min_length=10, max_length=200)
    password: str = Field(min_length=1, max_length=1024)


class PasswordChange(BaseModel):
    current: str = Field(min_length=1, max_length=1024)
    new: str = Field(min_length=1, max_length=1024)


class EmailIn(BaseModel):
    email: str = Field(min_length=3, max_length=254)


class SessionView(BaseModel):
    """A desktop's tokens. The browser gets cookies and an empty body."""

    access_token: str | None = None
    refresh_token: str | None = None
    expires_at: str


class Me(BaseModel):
    account_id: str
    email: str
    tier: str
    email_verified: bool


def _set_cookies(response: Response, session: accounts.Session) -> None:
    secure = cookies_secure()
    days = load_auth().tokens.refresh_days
    response.set_cookie(
        ACCESS_COOKIE,
        session.access_token,
        httponly=True,
        secure=secure,
        samesite="lax",
        path="/api",
        max_age=load_auth().tokens.access_minutes * 60,
    )
    response.set_cookie(
        REFRESH_COOKIE,
        session.refresh_token,
        httponly=True,
        secure=secure,
        samesite="strict",
        path="/api/auth",
        max_age=days * 86400,
    )
    response.set_cookie(
        CSRF_COOKIE,
        secrets.token_urlsafe(24),
        httponly=False,
        secure=secure,
        samesite="lax",
        path="/",
        max_age=days * 86400,
    )


def _clear_cookies(response: Response) -> None:
    response.delete_cookie(ACCESS_COOKIE, path="/api")
    response.delete_cookie(REFRESH_COOKIE, path="/api/auth")
    response.delete_cookie(CSRF_COOKIE, path="/")


def _site(request: Request) -> str:
    """Where links in email point: the configured public address, or in
    development the request's own origin."""
    return public_url() or str(request.base_url).rstrip("/")


def _view(session: accounts.Session, *, desktop: bool) -> SessionView:
    return SessionView(
        access_token=session.access_token if desktop else None,
        refresh_token=session.refresh_token if desktop else None,
        expires_at=session.access_expires_at.isoformat(),
    )


@router.post(
    "/register", status_code=status.HTTP_202_ACCEPTED, dependencies=[Depends(_rate)]
)
def register(payload: Registration, request: Request) -> dict[str, str]:
    try:
        accounts.register(
            payload.email,
            payload.password,
            verify_url=_site(request) + "/verify",
        )
    except accounts.AuthError as err:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, str(err)) from err
    return {"detail": "check your email to confirm the account"}


@router.post("/verify", dependencies=[Depends(_rate)])
def verify(payload: TokenIn) -> dict[str, str]:
    try:
        accounts.verify_email(payload.token)
    except accounts.AuthError as err:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, str(err)) from err
    return {"detail": "email confirmed"}


@router.post(
    "/verification/resend",
    status_code=status.HTTP_202_ACCEPTED,
    dependencies=[Depends(_rate), Depends(csrf_guard)],
)
def resend_verification(request: Request) -> dict[str, str]:
    """A fresh confirmation link for the signed-in account. The address is
    the account's own, never one from the request."""
    actor = web_actor(request)
    try:
        accounts.resend_verification(
            actor.owner_id, verify_url=_site(request) + "/verify"
        )
    except accounts.AlreadyVerifiedError as err:
        raise HTTPException(status.HTTP_409_CONFLICT, str(err)) from err
    except accounts.ResendTooSoonError as err:
        raise HTTPException(status.HTTP_429_TOO_MANY_REQUESTS, str(err)) from err
    except accounts.AuthError as err:
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, str(err)) from err
    return {"detail": "a new confirmation link is on its way"}


@router.post("/login", response_model=SessionView, dependencies=[Depends(_rate)])
def login(payload: Credentials, request: Request, response: Response) -> SessionView:
    try:
        session = accounts.login(
            payload.email,
            payload.password,
            ip=client_ip(request),
            client=payload.client,
        )
    except accounts.LockedOutError as err:
        raise HTTPException(status.HTTP_429_TOO_MANY_REQUESTS, str(err)) from err
    except accounts.AuthError as err:
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, str(err)) from err
    desktop = payload.client == "desktop"
    if not desktop:
        _set_cookies(response, session)
    return _view(session, desktop=desktop)


class RefreshIn(BaseModel):
    refresh_token: str | None = Field(default=None, max_length=200)


@router.post("/refresh", response_model=SessionView, dependencies=[Depends(_rate)])
def refresh_session(
    payload: RefreshIn, request: Request, response: Response
) -> SessionView:
    desktop = payload.refresh_token is not None
    token = payload.refresh_token or request.cookies.get(REFRESH_COOKIE)
    if not token:
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "sign in again")
    try:
        session = accounts.refresh(token)
    except accounts.AuthError as err:
        _clear_cookies(response)
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, str(err)) from err
    if not desktop:
        _set_cookies(response, session)
    return _view(session, desktop=desktop)


@router.post(
    "/logout",
    status_code=status.HTTP_204_NO_CONTENT,
    dependencies=[Depends(csrf_guard)],
)
def logout(request: Request, response: Response) -> None:
    header = request.headers.get("authorization", "")
    token = header.partition(" ")[2].strip() or request.cookies.get(ACCESS_COOKIE)
    if token:
        accounts.logout(token)
    _clear_cookies(response)


@router.post(
    "/password-reset/request",
    status_code=status.HTTP_202_ACCEPTED,
    dependencies=[Depends(_rate)],
)
def request_reset(payload: EmailIn, request: Request) -> dict[str, str]:
    accounts.request_password_reset(
        payload.email, reset_url=_site(request) + "/reset-password"
    )
    return {"detail": "if that email has an account, a reset link is on its way"}


@router.post("/password-reset/confirm", dependencies=[Depends(_rate)])
def confirm_reset(payload: NewPassword) -> dict[str, str]:
    try:
        accounts.reset_password(payload.token, payload.password)
    except accounts.AuthError as err:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, str(err)) from err
    return {"detail": "password changed; sign in again"}


@router.post(
    "/password",
    status_code=status.HTTP_204_NO_CONTENT,
    dependencies=[Depends(csrf_guard)],
)
def change_password(
    payload: PasswordChange, request: Request, response: Response
) -> None:
    actor = web_actor(request)
    try:
        accounts.change_password(actor.owner_id, payload.current, payload.new)
    except accounts.AuthError as err:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, str(err)) from err
    _clear_cookies(response)


@router.get("/me", response_model=Me)
def me(request: Request) -> Me:
    actor = web_actor(request)
    found = accounts.account(actor.owner_id)
    if found is None:
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "sign in")
    return Me(
        account_id=str(found.account_id),
        email=found.email,
        tier=found.tier,
        email_verified=found.email_verified,
    )


# --- desktop sign-in (phase 7) -------------------------------------------------


class DesktopAuthorize(BaseModel):
    code_challenge: str = Field(
        min_length=43, max_length=128, pattern=r"^[A-Za-z0-9_-]+$"
    )
    redirect_uri: str = Field(min_length=10, max_length=300)


class DesktopCode(BaseModel):
    code: str


class DesktopToken(BaseModel):
    code: str = Field(min_length=10, max_length=200)
    code_verifier: str = Field(
        min_length=43, max_length=128, pattern=r"^[A-Za-z0-9._~-]+$"
    )
    redirect_uri: str = Field(min_length=10, max_length=300)


@router.post(
    "/desktop/authorize",
    response_model=DesktopCode,
    dependencies=[Depends(csrf_guard), Depends(_rate)],
)
def desktop_authorize(payload: DesktopAuthorize, request: Request) -> DesktopCode:
    """The signed-in browser approves a desktop. Only a loopback redirect is
    accepted, so a code can't be sent to another site."""
    actor = web_actor(request)
    try:
        code = accounts.issue_desktop_code(
            actor.owner_id, payload.code_challenge, payload.redirect_uri
        )
    except accounts.AuthError as err:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, str(err)) from err
    return DesktopCode(code=code)


@router.post(
    "/desktop/token", response_model=SessionView, dependencies=[Depends(_rate)]
)
def desktop_token(payload: DesktopToken) -> SessionView:
    try:
        session = accounts.redeem_desktop_code(
            payload.code, payload.code_verifier, payload.redirect_uri
        )
    except accounts.AuthError as err:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, str(err)) from err
    return _view(session, desktop=True)
