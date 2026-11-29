from __future__ import annotations

from pathlib import Path
from typing import Literal

from pydantic import BaseModel, Field
from src.backend.common.config import PROJECT_ROOT
from src.backend.common.toml_cache import load_toml

DEFAULT_EMBEDDINGS_PATH = PROJECT_ROOT / "configs" / "embeddings.toml"


class EmbeddingPolicy(BaseModel):
    """Embedding model contract. Versioned in configs/embeddings.toml;
    the model name is the chunk_embeddings row key, so a model swap
    orphans old rows instead of mixing vectors."""

    embeddings_config_version: str
    model: str
    dimension: int = Field(ge=1)
    query_prefix: str
    document_prefix: str
    batch_size: int = Field(ge=1)
    min_similarity: float
    # Free the in-process encoders after this long without a search or an
    # upload (provider.release_idle_encoders).
    release_after_idle_seconds: float = Field(default=300, ge=0)
    # On a machine with this much RAM or less, CPU encoders skip weight
    # prepacking (encoders._options): far less committed memory, slower
    # embedding. 0 = never.
    lean_at_or_below_ram_gb: float = Field(default=8, ge=0)
    # Threads per encoder session; 0 = half the logical cores
    # (encoders.encoder_threads).
    encoder_threads: int = Field(default=0, ge=0)
    # Where the encoders run (common/accelerators.py): "auto" uses a GPU that
    # has passed its check, "gpu" checks again even after a failure, "cpu"
    # never tries one. Either GPU mode falls back to the CPU.
    encoder_device: Literal["auto", "gpu", "cpu"] = "auto"
    # Which GPU DirectML picks on a laptop with two.
    gpu_preference: Literal["high_performance", "minimum_power"] = "high_performance"
    # A small encoder that screens paragraph boundaries during indexing.
    # Its high-confidence merges skip the full embedding comparison; every
    # other boundary still runs through `model` above for the final
    # decision and the search windows. Disabling it falls back to the full
    # comparison everywhere.
    boundary_enabled: bool = True
    boundary_model: str = "Xenova/all-MiniLM-L6-v2"
    boundary_dimension: int = Field(default=384, ge=1)
    boundary_batch_size: int = Field(default=8, ge=1)


def load_embedding_policy(
    path: Path = DEFAULT_EMBEDDINGS_PATH,
) -> EmbeddingPolicy:
    raw = load_toml(path)
    return EmbeddingPolicy.model_validate(
        {
            "embeddings_config_version": raw["version"]["embeddings_config_version"],
            **raw["model"],
            **raw["ingest"],
            **raw["query"],
            **raw.get("memory", {}),
            **raw.get("cpu", {}),
            **raw.get("device", {}),
            **raw.get("boundary", {}),
        }
    )
