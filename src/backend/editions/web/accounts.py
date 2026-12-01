"""Web accounts: passwords, sessions, verification, throttling (security rule 7).

- Passwords are hashed with scrypt (memory-hard, standard library), with the
  parameters stored in each hash so the cost can rise later. An unknown
  email still costs one hash, so timing doesn't reveal which emails exist.
- Every token is a random 256-bit value, stored only as its SHA-256 hash:
  short-lived access tokens, rotating refresh tokens, one-time email
  verification and password-reset tokens. Signing out or changing the
  password deletes them, which revokes them at once.
- A refresh token belongs to a family. Rotating it marks it used; presenting
  a used one again means someone else has a copy, so the whole family is
  revoked.
- Failed sign-ins are throttled per normalized email and per client IP.
- Lookups that happen before anyone is signed in run in the system scope;
  everything else runs as the account itself, under row-level security.
- Mail goes through `send_mail` (`mail.py`): SMTP when it's configured,
  otherwise an outbox that prints. A sent message's body is never logged.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import math
import secrets
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID, uuid4

from src.backend.common.db import connection
from src.backend.editions.web import mail
from src.backend.editions.web.config import load_auth
from src.backend.ports.actor import Actor, bind, system_scope

ACCESS, REFRESH = "access", "refresh"
VERIFY_EMAIL, RESET_PASSWORD = "verify_email", "reset_password"


class AuthError(Exception):
    """A sign-in problem the client may see. Messages never say whether an
    email has an account."""


class LockedOutError(AuthError):
    pass


@dataclass(frozen=True)
class Session:
    access_token: str
    refresh_token: str
    account_id: UUID
    access_expires_at: datetime


@dataclass(frozen=True)
class Account:
    account_id: UUID
    email: str
    tier: str
    email_verified: bool


# --- passwords ---------------------------------------------------------------


def normalize_email(email: str) -> str:
    value = email.strip().lower()
    local, _, domain = value.partition("@")
    if not local or "." not in domain or len(value) > 254:
        raise AuthError("enter a valid email address")
    return value


def validate_password(password: str) -> str:
    rules = load_auth().passwords
    if not rules.min_length <= len(password) <= rules.max_length:
        raise AuthError(
            f"use a password of {rules.min_length} to {rules.max_length} characters"
        )
    return password


def hash_password(password: str) -> str:
    rules = load_auth().passwords
    salt = secrets.token_bytes(16)
    digest = hashlib.scrypt(
        password.encode("utf-8"),
        salt=salt,
        n=rules.scrypt_n,
        r=rules.scrypt_r,
        p=rules.scrypt_p,
        maxmem=256 * 1024 * 1024,
    )
    encode = base64.urlsafe_b64encode
    return (
        f"scrypt${rules.scrypt_n}${rules.scrypt_r}${rules.scrypt_p}$"
        f"{encode(salt).decode()}${encode(digest).decode()}"
    )


def verify_password(password: str, stored: str) -> bool:
    try:
        scheme, n, r, p, salt, expected = stored.split("$")
    except ValueError:
        return False
    if scheme != "scrypt":
        return False
    digest = hashlib.scrypt(
        password.encode("utf-8"),
        salt=base64.urlsafe_b64decode(salt),
        n=int(n),
        r=int(r),
        p=int(p),
        maxmem=256 * 1024 * 1024,
    )
    return hmac.compare_digest(digest, base64.urlsafe_b64decode(expected))


_DUMMY_HASH: str | None = None


def _dummy_hash() -> str:
    global _DUMMY_HASH
    if _DUMMY_HASH is None:
        _DUMMY_HASH = hash_password(secrets.token_urlsafe(16))
    return _DUMMY_HASH


# --- tokens -------------------------------------------------------------------


def _digest(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def _now() -> datetime:
    return datetime.now(UTC)


def _issue(
    conn: Any,
    account_id: UUID,
    kind: str,
    lifetime: timedelta,
    *,
    client: str = "web",
    family: UUID | None = None,
) -> str:
    token = secrets.token_urlsafe(32)
    conn.execute(
        "INSERT INTO auth_tokens (token_hash, account_id, kind, client, family,"
        " expires_at) VALUES (:hash, :account, :kind, :client, :family, :expires)",
        {
            "hash": _digest(token),
            "account": account_id,
            "kind": kind,
            "client": client,
            "family": family,
            "expires": _now() + lifetime,
        },
    )
    return token


def _token_row(conn: Any, token: str, kind: str) -> dict[str, Any] | None:
    row: dict[str, Any] | None = conn.execute(
        "SELECT token_hash, account_id, kind, client, family, expires_at, used_at"
        " FROM auth_tokens WHERE token_hash = :hash AND kind = :kind",
        {"hash": _digest(token), "kind": kind},
    ).fetchone()
    return row


def _session(conn: Any, account_id: UUID, client: str, family: UUID) -> Session:
    lifetimes = load_auth().tokens
    access_life = timedelta(minutes=lifetimes.access_minutes)
    access = _issue(conn, account_id, ACCESS, access_life, client=client, family=family)
    refresh = _issue(
        conn,
        account_id,
        REFRESH,
        timedelta(days=lifetimes.refresh_days),
        client=client,
        family=family,
    )
    return Session(access, refresh, account_id, _now() + access_life)


# --- mail ------------------------------------------------------------------------

OUTBOX = mail.OUTBOX  # local runs and tests: what would have been sent


def send_mail(to: str, subject: str, body: str) -> None:
    mail.send(to, subject, body)


# --- throttle --------------------------------------------------------------------


def _throttle_keys(email: str, ip: str | None) -> list[str]:
    keys = [f"email:{email}"]
    if ip:
        keys.append(f"ip:{ip}")
    return keys


def _locked(conn: Any, keys: list[str]) -> bool:
    rules = load_auth().throttle
    since = _now() - timedelta(seconds=max(rules.window_seconds, rules.lockout_seconds))
    for key in keys:
        rows = conn.execute(
            "SELECT failed_at FROM login_failures"
            " WHERE key = :key AND failed_at >= :since ORDER BY failed_at DESC",
            {"key": key, "since": since},
        ).fetchall()
        recent = [
            r
            for r in rows
            if r["failed_at"] >= _now() - timedelta(seconds=rules.window_seconds)
        ]
        if len(recent) >= rules.max_failures and rows[0][
            "failed_at"
        ] >= _now() - timedelta(seconds=rules.lockout_seconds):
            return True
    return False


# --- flows -------------------------------------------------------------------------


def register(email: str, password: str, *, verify_url: str) -> None:
    """Create an unverified account and mail a verification link. An email
    that already has an account gets a notice instead; the caller's answer
    is the same either way, so registration can't probe for accounts."""
    email = normalize_email(email)
    validate_password(password)
    password_hash = hash_password(password)
    with system_scope(), connection() as conn:
        existing = conn.execute(
            "SELECT account_id FROM accounts WHERE email = :email", {"email": email}
        ).fetchone()
        if existing is not None:
            conn.commit()
            send_mail(
                email,
                "Someone tried to create a Stacks account with your email",
                "Someone tried to create a Stacks account with this email address.\n\n"
                "If that was you, sign in instead, or reset your password if you've"
                " forgotten it. If it wasn't you, you can ignore this email.\n",
            )
            return
        account_id = uuid4()
        conn.execute(
            "INSERT INTO accounts (account_id, email, password_hash)"
            " VALUES (:id, :email, :hash)",
            {"id": account_id, "email": email, "hash": password_hash},
        )
        token = _issue(
            conn,
            account_id,
            VERIFY_EMAIL,
            timedelta(hours=load_auth().tokens.verify_email_hours),
        )
        conn.commit()
    _seed_identity(account_id)
    hours = load_auth().tokens.verify_email_hours
    send_mail(
        email,
        "Confirm your Stacks email",
        f"Confirm your email to start using Stacks:\n\n{verify_url}?token={token}\n\n"
        f"The link works once and expires in {hours} hours. If you didn't sign up,"
        " you can ignore this email.\n",
    )


class AlreadyVerifiedError(AuthError):
    """The account's email is already confirmed."""


class ResendTooSoonError(AuthError):
    """A confirmation email went out moments ago."""


def resend_verification(account_id: UUID, *, verify_url: str) -> None:
    """Mail a fresh confirmation link to a signed-in account that hasn't
    confirmed its email. The first link expires, and mail gets lost; without
    this the account could never use Stacks credits.

    Links sent earlier stop working, so only the newest email counts. One
    email per `verification_resend_seconds`, so the button can't flood an
    inbox."""
    config = load_auth()
    wait = timedelta(seconds=config.rate_limits.verification_resend_seconds)
    with system_scope(), connection() as conn:
        row = conn.execute(
            "SELECT email, email_verified_at FROM accounts WHERE account_id = :id"
            " FOR NO KEY UPDATE",
            {"id": account_id},
        ).fetchone()
        if row is None:
            raise AuthError("sign in")
        if row["email_verified_at"] is not None:
            raise AlreadyVerifiedError("your email is already confirmed")
        latest = conn.execute(
            "SELECT max(created_at) AS sent_at FROM auth_tokens"
            " WHERE account_id = :id AND kind = :kind",
            {"id": account_id, "kind": VERIFY_EMAIL},
        ).fetchone()
        if latest["sent_at"] is not None and latest["sent_at"] > _now() - wait:
            left = latest["sent_at"] + wait - _now()
            raise ResendTooSoonError(
                "a confirmation email was just sent; check your inbox, then try"
                f" again in {_wait_text(left)}"
            )
        conn.execute(
            "DELETE FROM auth_tokens WHERE account_id = :id AND kind = :kind",
            {"id": account_id, "kind": VERIFY_EMAIL},
        )
        token = _issue(
            conn,
            account_id,
            VERIFY_EMAIL,
            timedelta(hours=config.tokens.verify_email_hours),
        )
        email = row["email"]
        conn.commit()
    send_mail(
        email,
        "Confirm your Stacks email",
        f"Confirm your email to start using Stacks:\n\n{verify_url}?token={token}\n\n"
        f"The link works once and expires in {config.tokens.verify_email_hours}"
        " hours. Links from earlier emails no longer work.\n",
    )


def _wait_text(left: timedelta) -> str:
    seconds = max(1, math.ceil(left.total_seconds()))
    if seconds < 90:
        return f"{seconds} seconds" if seconds != 1 else "1 second"
    return f"{math.ceil(seconds / 60)} minutes"


def _seed_identity(account_id: UUID) -> None:
    """Nothing to seed yet: an account's rows are created by its own actions.
    Kept as the hook where a new account's defaults would go."""
    del account_id


def verify_email(token: str) -> None:
    with system_scope(), connection() as conn:
        row = _token_row(conn, token, VERIFY_EMAIL)
        if row is None or row["used_at"] is not None or row["expires_at"] < _now():
            raise AuthError("this confirmation link is invalid or expired")
        conn.execute(
            "UPDATE accounts SET email_verified_at = now() WHERE account_id = :id",
            {"id": row["account_id"]},
        )
        conn.execute(
            "UPDATE auth_tokens SET used_at = now() WHERE token_hash = :hash",
            {"hash": row["token_hash"]},
        )
        conn.commit()


def login(email: str, password: str, *, ip: str | None, client: str = "web") -> Session:
    try:
        email = normalize_email(email)
    except AuthError:
        raise AuthError("email or password is incorrect") from None
    keys = _throttle_keys(email, ip)
    with system_scope(), connection() as conn:
        if _locked(conn, keys):
            raise LockedOutError("too many attempts; try again in a few minutes")
        row = conn.execute(
            "SELECT account_id, password_hash FROM accounts WHERE email = :email",
            {"email": email},
        ).fetchone()
        valid = verify_password(
            password, row["password_hash"] if row else _dummy_hash()
        )
        if row is None or not valid:
            for key in keys:
                conn.execute(
                    "INSERT INTO login_failures (key) VALUES (:key)", {"key": key}
                )
            conn.commit()
            raise AuthError("email or password is incorrect")
        for key in keys:
            conn.execute("DELETE FROM login_failures WHERE key = :key", {"key": key})
        session = _session(conn, row["account_id"], client, uuid4())
        conn.commit()
    return session


def refresh(token: str) -> Session:
    with system_scope(), connection() as conn:
        row = _token_row(conn, token, REFRESH)
        if row is None or row["expires_at"] < _now():
            raise AuthError("sign in again")
        if row["used_at"] is not None:
            # A rotated token presented again: someone else holds a copy.
            conn.execute(
                "DELETE FROM auth_tokens WHERE family = :family",
                {"family": row["family"]},
            )
            conn.commit()
            raise AuthError("sign in again")
        conn.execute(
            "UPDATE auth_tokens SET used_at = now() WHERE token_hash = :hash",
            {"hash": row["token_hash"]},
        )
        conn.execute(
            "DELETE FROM auth_tokens WHERE family = :family AND kind = :kind",
            {"family": row["family"], "kind": ACCESS},
        )
        session = _session(conn, row["account_id"], row["client"], row["family"])
        conn.commit()
    return session


def authenticate(access_token: str) -> UUID | None:
    """The account an access token belongs to, or None."""
    with system_scope(), connection() as conn:
        row = _token_row(conn, access_token, ACCESS)
    if row is None or row["expires_at"] < _now():
        return None
    return UUID(str(row["account_id"]))


def logout(access_token: str) -> None:
    with system_scope(), connection() as conn:
        row = _token_row(conn, access_token, ACCESS)
        if row is not None and row["family"] is not None:
            conn.execute(
                "DELETE FROM auth_tokens WHERE family = :family",
                {"family": row["family"]},
            )
            conn.commit()


def change_password(account_id: UUID, current: str, new: str) -> None:
    validate_password(new)
    with bind(_web_actor(account_id)), connection() as conn:
        row = conn.execute(
            "SELECT password_hash FROM accounts WHERE account_id = :id",
            {"id": account_id},
        ).fetchone()
        if row is None or not verify_password(current, row["password_hash"]):
            raise AuthError("the current password is incorrect")
        _set_password(conn, account_id, new)
        conn.commit()


def _set_password(conn: Any, account_id: UUID, password: str) -> None:
    conn.execute(
        "UPDATE accounts SET password_hash = :hash, password_changed_at = now()"
        " WHERE account_id = :id",
        {"hash": hash_password(password), "id": account_id},
    )
    # Every session, on every device, ends with the old password.
    conn.execute("DELETE FROM auth_tokens WHERE account_id = :id", {"id": account_id})


def request_password_reset(email: str, *, reset_url: str) -> None:
    """Mail a reset link if the email has an account. The answer to the
    caller is the same either way."""
    try:
        email = normalize_email(email)
    except AuthError:
        return
    with system_scope(), connection() as conn:
        row = conn.execute(
            "SELECT account_id FROM accounts WHERE email = :email", {"email": email}
        ).fetchone()
        if row is None:
            return
        token = _issue(
            conn,
            row["account_id"],
            RESET_PASSWORD,
            timedelta(minutes=load_auth().tokens.reset_password_minutes),
        )
        conn.commit()
    minutes = load_auth().tokens.reset_password_minutes
    send_mail(
        email,
        "Reset your Stacks password",
        f"Reset your Stacks password:\n\n{reset_url}?token={token}\n\n"
        f"The link works once and expires in {minutes} minutes. If you didn't ask"
        " for this, ignore this email; your password stays the same.\n",
    )


def reset_password(token: str, new: str) -> None:
    validate_password(new)
    with system_scope(), connection() as conn:
        row = _token_row(conn, token, RESET_PASSWORD)
        if row is None or row["used_at"] is not None or row["expires_at"] < _now():
            raise AuthError("this reset link is invalid or expired")
        _set_password(conn, row["account_id"], new)
        conn.commit()


def account(account_id: UUID) -> Account | None:
    with bind(_web_actor(account_id)), connection() as conn:
        row = conn.execute(
            "SELECT account_id, email, tier, email_verified_at FROM accounts"
            " WHERE account_id = :id",
            {"id": account_id},
        ).fetchone()
    if row is None:
        return None
    return Account(
        account_id=UUID(str(row["account_id"])),
        email=row["email"],
        tier=row["tier"],
        email_verified=row["email_verified_at"] is not None,
    )


def _web_actor(account_id: UUID) -> Actor:
    return Actor(owner_id=account_id, edition="web", authenticated_by="session")


# --- desktop sign-in (phase 7) ---------------------------------------------------
#
# Authorization code with PKCE through a loopback redirect (RFC 8252). The
# desktop opens the web sign-in page with a challenge and its loopback
# address; the signed-in browser approves, the page sends the browser to the
# loopback with a one-time code, and the desktop trades the code plus the
# challenge's verifier for tokens. The code is useless without the verifier,
# which never leaves the desktop.

DESKTOP_CODE_MINUTES = 5
_LOOPBACK_HOSTS = {"127.0.0.1", "localhost", "[::1]"}


def is_loopback_redirect(uri: str) -> bool:
    from urllib.parse import urlsplit

    try:
        parts = urlsplit(uri)
        port = parts.port
    except ValueError:
        return False
    return (
        parts.scheme == "http"
        and parts.hostname is not None
        and (parts.netloc.rsplit(":", 1)[0] in _LOOPBACK_HOSTS)
        and port is not None
        and not parts.username
        and not parts.password
        and not parts.fragment
    )


def _challenge_of(verifier: str) -> str:
    import base64

    digest = hashlib.sha256(verifier.encode("ascii")).digest()
    return base64.urlsafe_b64encode(digest).rstrip(b"=").decode("ascii")


def issue_desktop_code(account_id: UUID, code_challenge: str, redirect_uri: str) -> str:
    if not is_loopback_redirect(redirect_uri):
        raise AuthError("the desktop must sign in through its own loopback address")
    code = secrets.token_urlsafe(32)
    with system_scope(), connection() as conn:
        conn.execute(
            "INSERT INTO desktop_auth_codes (code_hash, account_id, code_challenge,"
            " redirect_uri, expires_at) VALUES (:h, :a, :c, :r, :e)",
            {
                "h": _digest(code),
                "a": account_id,
                "c": code_challenge,
                "r": redirect_uri,
                "e": _now() + timedelta(minutes=DESKTOP_CODE_MINUTES),
            },
        )
        conn.commit()
    return code


def redeem_desktop_code(code: str, code_verifier: str, redirect_uri: str) -> Session:
    """Trade a code for a desktop session. The code works once, whatever
    the outcome, and only with its own verifier and redirect."""
    with system_scope(), connection() as conn:
        row = conn.execute(
            "DELETE FROM desktop_auth_codes WHERE code_hash = :h"
            " RETURNING account_id, code_challenge, redirect_uri, expires_at",
            {"h": _digest(code)},
        ).fetchone()
        conn.commit()
        if (
            row is None
            or row["expires_at"] < _now()
            or row["redirect_uri"] != redirect_uri
            or not secrets.compare_digest(
                _challenge_of(code_verifier), row["code_challenge"]
            )
        ):
            raise AuthError(
                "sign-in expired or didn't match; try again from the desktop"
            )
        session = _session(conn, row["account_id"], "desktop", uuid4())
        conn.commit()
    return session
