from __future__ import annotations

import tomllib
from functools import cache
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, Field
from src.backend.common.config import PROJECT_ROOT

DEFAULT_RUNTIME_PATH = PROJECT_ROOT / "configs" / "runtime.toml"

Tier = Literal["starter", "standard", "large"]


class Asset(BaseModel):
    file: str
    sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    size_bytes: int = Field(gt=0)


class LlamaCppConfig(BaseModel):
    build: str
    port: int = Field(ge=1024, le=65535)
    context_size: int = Field(ge=512)
    reasoning_budget: int
    startup_timeout_seconds: float = Field(gt=0)
    # Unload the model's weights and KV cache after this long without a
    # request; the next request loads them again (-1 keeps them loaded).
    sleep_idle_seconds: int = Field(default=600, ge=-1)
    # Ceiling on llama-server's RAM prompt cache. Its default is 8 GiB.
    cache_ram_mib: int = Field(default=1024, ge=0)
    # Threads for generating tokens and for reading the prompt; 0 = auto
    # (server.thread_counts).
    threads: int = Field(default=0, ge=0)
    threads_batch: int = Field(default=0, ge=0)
    assets: dict[str, Asset]

    def download_url(self, asset: Asset) -> str:
        return (
            "https://github.com/ggml-org/llama.cpp/releases/download/"
            f"{self.build}/{asset.file}"
        )


class CatalogModel(BaseModel):
    id: str
    label: str
    tier: Tier
    repo: str
    file: str
    sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    size_bytes: int = Field(gt=0)
    min_ram_gb: int = Field(ge=1)
    license: str
    notes: str = ""
    revision: str = "main"
    # Models the user added (runtime/user_models.py). `local_path` is a
    # .gguf they pointed at on this computer: used in place, never copied.
    added_by_user: bool = False
    local_path: str | None = None

    @property
    def download_url(self) -> str:
        from urllib.parse import quote

        return (
            f"https://huggingface.co/{quote(self.repo, safe='/')}/resolve/"
            f"{quote(self.revision, safe='')}/{quote(self.file, safe='/')}"
        )


class RuntimeConfig(BaseModel):
    runtime_config_version: str
    llama_cpp: LlamaCppConfig
    models: list[CatalogModel]

    def model(self, model_id: str) -> CatalogModel | None:
        return next((m for m in self.models if m.id == model_id), None)


@cache
def _load(path: Path) -> RuntimeConfig:
    with path.open("rb") as config_file:
        raw = tomllib.load(config_file)
    return RuntimeConfig(
        runtime_config_version=raw["version"]["runtime_config_version"],
        llama_cpp=LlamaCppConfig(**raw["llama_cpp"]),
        models=[CatalogModel(**entry) for entry in raw["models"]],
    )


def load_runtime_config(path: Path = DEFAULT_RUNTIME_PATH) -> RuntimeConfig:
    return _load(path)
