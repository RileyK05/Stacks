from __future__ import annotations

from pathlib import Path

from pydantic import BaseModel, Field, model_validator
from src.backend.common.config import PROJECT_ROOT
from src.backend.common.toml_cache import load_toml


class PassagePolicy(BaseModel):
    version: str
    semantic_enabled: bool
    target_tokens: int = Field(ge=32)
    min_alnum_chars: int = Field(default=40, ge=0)
    boundary_similarity: float = Field(ge=-1, le=1)
    # The small screen encoder's cosine scale: above this, a boundary is
    # merged without running the full embedding comparison. Calibrated on
    # the probability textbook: 0.37 looked safe on a 200-page slice but
    # merged three boundaries the full model split on the whole book; the
    # highest split score was 0.4497, so 0.45 keeps every decision and
    # still skips about half of the merge candidates. Set to 1.0 (or
    # disable the boundary model) to always compare.
    boundary_screen_similarity: float = Field(default=0.45, ge=-1, le=1)
    search_window_tokens: int = Field(ge=32)
    retrieved_passage_tokens: int = Field(ge=32)
    generation_material_tokens: int = Field(ge=32)
    window_overlap_tokens: int = Field(ge=0)
    context_neighbors: int = Field(ge=0)
    context_similarity: float = Field(ge=-1, le=1)
    similarity_neighbors: int = Field(ge=0)
    similarity_floor: float = Field(ge=-1, le=1)
    similarity_block_rows: int = Field(ge=1)

    @model_validator(mode="after")
    def valid_sizes(self) -> PassagePolicy:
        if self.generation_material_tokens < self.retrieved_passage_tokens:
            raise ValueError("material budget is smaller than one retrieved passage")
        if self.window_overlap_tokens >= self.search_window_tokens:
            raise ValueError("window overlap must be smaller than its window")
        return self


def load_policy(path: Path | None = None) -> PassagePolicy:
    return PassagePolicy.model_validate(
        load_toml(path or PROJECT_ROOT / "configs" / "passages.toml")
    )
