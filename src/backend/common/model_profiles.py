"""Per-model generation profiles.

One TOML file per model in `configs/models/`: whether the model reasons
before answering, how long it may write, and its sampling temperature.
A model without a profile uses `[generation]` in configs/models.toml.
Profiles are matched by the model name the endpoint is called with —
the catalog id for the bundled runtime, the provider's model id for a
connection — or any of the profile's `aliases`.

Reasoning is off by default because small models spend most of their
budget thinking when allowed (decision 012); a reasoning-first model
(K2 Horizon) gets it on, with room to finish.
"""

from __future__ import annotations

from functools import cache
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, Field, model_validator
from src.backend.common.config import PROJECT_ROOT
from src.backend.common.toml_cache import load_toml

PROFILES_DIR = PROJECT_ROOT / "configs" / "models"


class ModelProfile(BaseModel):
    model: str
    aliases: tuple[str, ...] = ()
    reasoning: bool = False
    max_output_tokens: int | None = Field(default=None, ge=1)
    output_token_limit: int | None = Field(default=None, ge=1)
    context_window_tokens: int | None = Field(default=None, ge=1)
    temperature: float | None = Field(default=None, ge=0.0, le=2.0)
    allow_local_fallback: bool = True
    # Native Anthropic path only: the pinned `output_config.effort`, and
    # whether a policy refusal re-runs on the server-side fallback model.
    effort: Literal["low", "medium", "high", "xhigh", "max"] | None = None
    refusal_fallback: bool = False
    notes: str = ""

    @model_validator(mode="after")
    def output_limit_covers_profile_maximum(self) -> ModelProfile:
        if (
            self.max_output_tokens is not None
            and self.output_token_limit is not None
            and self.max_output_tokens > self.output_token_limit
        ):
            raise ValueError("max_output_tokens cannot exceed output_token_limit")
        return self


@cache
def _load(directory: Path) -> dict[str, ModelProfile]:
    profiles: dict[str, ModelProfile] = {}
    if not directory.is_dir():
        return profiles
    for path in sorted(directory.glob("*.toml")):
        raw = load_toml(path)
        profile = ModelProfile(
            model=raw.get("model", path.stem),
            **{key: value for key, value in raw.items() if key != "model"},
        )
        for name in (profile.model, *profile.aliases):
            profiles[name.casefold()] = profile
    return profiles


def profile_for(model: str, directory: Path = PROFILES_DIR) -> ModelProfile | None:
    return _load(directory).get(model.casefold())
