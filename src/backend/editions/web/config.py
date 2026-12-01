"""The web edition's configuration: tiers, sign-in, and the environment.

Versioned tunables live in `configs/tiers.toml` and `configs/auth.toml`.
Secrets come only from the environment (security rule 1):

- `STACKS_PG_DSN`: the database.
- `STACKS_KEY_ENCRYPTION_KEY`: a Fernet key that encrypts accounts' own
  provider keys at rest.
- `STACKS_PLATFORM_<PRESET>_KEY` (for example `STACKS_PLATFORM_ANTHROPIC_KEY`):
  the platform's provider keys.
- `STACKS_COOKIE_SECURE`: `0` only for plain-http development.

In production the app refuses to start without the database and the master
key, and with insecure cookies (`require_production_config`).
"""

from __future__ import annotations

import os
import tomllib
from functools import cache
from pathlib import Path

from pydantic import BaseModel, ConfigDict, Field, model_validator

CONFIGS = Path(__file__).resolve().parents[4] / "configs"


class TaskModel(BaseModel):
    model_config = ConfigDict(extra="forbid")
    preset: str
    model: str


class Tier(BaseModel):
    model_config = ConfigDict(extra="forbid")
    weekly_tokens: int = Field(gt=0)
    weekly_ingestion_tokens: int = Field(gt=0)
    max_course_storage_bytes: int = Field(gt=0)
    max_total_storage_bytes: int = Field(gt=0)
    default: TaskModel
    tasks: dict[str, TaskModel] = Field(default_factory=dict)

    def model_for(self, task: str) -> TaskModel:
        return self.tasks.get(task, self.default)


class Breaker(BaseModel):
    model_config = ConfigDict(extra="forbid")
    daily_platform_tokens: int = Field(gt=0)
    weekly_platform_tokens: int = Field(gt=0)


class TiersConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")
    version: dict[str, str]
    breaker: Breaker
    tiers: dict[str, Tier]
    output_caps: dict[str, int]

    @model_validator(mode="after")
    def _routes_exist(self) -> TiersConfig:
        from src.backend.common import model_profiles, providers
        from src.backend.common.schemas.base import KNOWN_GENERATION_TASKS

        if set(self.tiers) != {"free", "paid"}:
            raise ValueError("tiers.toml defines exactly the free and paid tiers")
        presets = providers.load_models_config().presets
        for name, tier in self.tiers.items():
            unknown = set(tier.tasks) - KNOWN_GENERATION_TASKS
            if unknown:
                raise ValueError(f"tier {name} routes unknown tasks: {sorted(unknown)}")
            for route in (tier.default, *tier.tasks.values()):
                if route.preset not in presets or route.preset == "local":
                    raise ValueError(
                        f"tier {name}: no platform preset {route.preset!r}"
                    )
                if model_profiles.profile_for(route.model) is None:
                    raise ValueError(
                        f"tier {name}: {route.model!r} has no profile"
                        " in configs/models/"
                    )
        if "default" not in self.output_caps:
            raise ValueError("output_caps needs a default")
        return self

    def output_cap(self, task: str) -> int:
        return self.output_caps.get(task, self.output_caps["default"])


class Passwords(BaseModel):
    model_config = ConfigDict(extra="forbid")
    min_length: int = Field(ge=8)
    max_length: int = Field(ge=8)
    scrypt_n: int = Field(ge=2)
    scrypt_r: int = Field(ge=1)
    scrypt_p: int = Field(ge=1)


class Tokens(BaseModel):
    model_config = ConfigDict(extra="forbid")
    access_minutes: int = Field(gt=0)
    refresh_days: int = Field(gt=0)
    verify_email_hours: int = Field(gt=0)
    reset_password_minutes: int = Field(gt=0)


class Throttle(BaseModel):
    model_config = ConfigDict(extra="forbid")
    max_failures: int = Field(gt=0)
    window_seconds: int = Field(gt=0)
    lockout_seconds: int = Field(gt=0)
    trust_forwarded_for: bool


class RateLimits(BaseModel):
    model_config = ConfigDict(extra="forbid")
    proxy_per_minute: int = Field(gt=0)
    auth_per_minute: int = Field(gt=0)
    verification_resend_seconds: int = Field(gt=0)
    export_per_minute: int = Field(gt=0)


class AuthConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")
    version: dict[str, str]
    passwords: Passwords
    tokens: Tokens
    throttle: Throttle
    rate_limits: RateLimits


@cache
def load_tiers(path: Path = CONFIGS / "tiers.toml") -> TiersConfig:
    return TiersConfig.model_validate(tomllib.loads(path.read_text(encoding="utf-8")))


@cache
def load_auth(path: Path = CONFIGS / "auth.toml") -> AuthConfig:
    return AuthConfig.model_validate(tomllib.loads(path.read_text(encoding="utf-8")))


def database_dsn() -> str | None:
    return os.environ.get("STACKS_PG_DSN", "").strip() or None


def public_url() -> str | None:
    """The site's own address (`https://stacks.example`), for links in email.

    Production must set it: building a link from the request's Host header
    would let anyone who can reach the server mail a reset link pointing at
    their own site. Development falls back to the request's address."""
    value = os.environ.get("STACKS_PUBLIC_URL", "").strip().rstrip("/")
    return value or None


def master_key() -> str | None:
    return os.environ.get("STACKS_KEY_ENCRYPTION_KEY", "").strip() or None


def platform_key(preset: str) -> str | None:
    return os.environ.get(f"STACKS_PLATFORM_{preset.upper()}_KEY", "").strip() or None


def cookies_secure() -> bool:
    return os.environ.get("STACKS_COOKIE_SECURE", "1").strip() != "0"


class InsecureConfigurationError(RuntimeError):
    pass


def require_production_config() -> None:
    """Refuse to serve production with a missing or unsafe secret."""
    from src.backend.common.config import get_settings

    if get_settings().app_env != "production":
        return
    problems = []
    if database_dsn() is None:
        problems.append("STACKS_PG_DSN is not set")
    key = master_key()
    if key is None:
        problems.append("STACKS_KEY_ENCRYPTION_KEY is not set")
    else:
        from cryptography.fernet import Fernet

        try:
            Fernet(key.encode())
        except ValueError:
            problems.append("STACKS_KEY_ENCRYPTION_KEY is not a valid Fernet key")
    if not cookies_secure():
        problems.append("STACKS_COOKIE_SECURE=0 is for plain-http development only")
    url = public_url()
    if url is None:
        problems.append("STACKS_PUBLIC_URL is not set")
    elif not url.startswith("https://"):
        problems.append("STACKS_PUBLIC_URL must be an https:// address")
    if problems:
        raise InsecureConfigurationError(
            "refusing to start the web edition: " + "; ".join(problems)
        )
