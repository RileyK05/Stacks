"""An account's own provider keys on web (security rule 13).

Encrypted at rest with Fernet under the deployment's master key
(`STACKS_KEY_ENCRYPTION_KEY`), stored per account and preset, and
**write-only**: after saving, the client only ever sees the last four
characters. A call routed to an own key is never counted against a budget
(metering.route_model). `account_keys` is under row-level security with no
system-scope exception: only the owning account can read its keys.
"""

from __future__ import annotations

from cryptography.fernet import Fernet
from fastapi import APIRouter, HTTPException, status
from pydantic import BaseModel, Field
from src.backend.common.db import connection
from src.backend.editions.web.config import master_key


class KeyUnavailableError(RuntimeError):
    pass


def _fernet() -> Fernet:

    key = master_key()
    if key is None:
        raise KeyUnavailableError(
            "own keys need STACKS_KEY_ENCRYPTION_KEY on the server"
        )
    return Fernet(key.encode())


def _known_preset(preset: str) -> None:
    from src.backend.common import providers

    presets = providers.load_models_config().presets
    if (
        preset not in presets
        or preset in ("local", "stacks_account")
        or not presets[preset].requires_key
    ):
        raise HTTPException(status.HTTP_404_NOT_FOUND, "unknown provider")


def save(preset: str, secret: str) -> str:
    token = _fernet().encrypt(secret.encode("utf-8"))
    last4 = secret[-4:]
    with connection() as conn:
        conn.execute(
            "INSERT INTO account_keys (preset, ciphertext, last4) VALUES (:p, :c, :l)"
            " ON CONFLICT (owner_id, preset) DO UPDATE"
            " SET ciphertext = excluded.ciphertext, last4 = excluded.last4,"
            " updated_at = now()",
            {"p": preset, "c": token, "l": last4},
        )
        conn.commit()
    return last4


def load(preset: str) -> str | None:
    """The bound account's own key for `preset`, decrypted, or None."""
    with connection() as conn:
        row = conn.execute(
            "SELECT ciphertext FROM account_keys WHERE preset = :p", {"p": preset}
        ).fetchone()
    if row is None:
        return None
    try:
        plain: bytes = _fernet().decrypt(bytes(row["ciphertext"]))
        return plain.decode("utf-8")
    except KeyUnavailableError:
        return None


def listing() -> list[dict[str, str]]:
    with connection() as conn:
        rows = conn.execute(
            "SELECT preset, last4, updated_at FROM account_keys ORDER BY preset"
        ).fetchall()
    return [
        {
            "preset": r["preset"],
            "last4": r["last4"],
            "updated_at": r["updated_at"].isoformat(),
        }
        for r in rows
    ]


def delete(preset: str) -> None:
    with connection() as conn:
        conn.execute("DELETE FROM account_keys WHERE preset = :p", {"p": preset})
        conn.commit()


router = APIRouter(prefix="/account/keys", tags=["account"])


class KeyIn(BaseModel):
    key: str = Field(min_length=8, max_length=512)


class KeyView(BaseModel):
    preset: str
    last4: str
    updated_at: str


class KeyProvider(BaseModel):
    preset: str
    label: str


@router.get("/providers", response_model=list[KeyProvider])
def key_providers() -> list[dict[str, str]]:
    """The providers an own key is used for: the ones the account's tier
    routes to. A key for any other provider would never be called."""
    from src.backend.common import providers
    from src.backend.editions.web.metering import routed_presets

    presets = providers.load_models_config().presets
    return [
        {"preset": name, "label": presets[name].label}
        for name in routed_presets()
        if name in presets and presets[name].requires_key
    ]


@router.get("", response_model=list[KeyView])
def list_keys() -> list[dict[str, str]]:
    return listing()


@router.put("/{preset}", response_model=KeyView)
def put_key(preset: str, payload: KeyIn) -> dict[str, str]:
    _known_preset(preset)
    try:
        save(preset, payload.key.strip())
    except KeyUnavailableError as err:
        raise HTTPException(status.HTTP_503_SERVICE_UNAVAILABLE, str(err)) from err
    return next(item for item in listing() if item["preset"] == preset)


@router.delete("/{preset}", status_code=status.HTTP_204_NO_CONTENT)
def delete_key(preset: str) -> None:
    _known_preset(preset)
    delete(preset)
