from __future__ import annotations

from pydantic import BaseModel, Field
from src.backend.common.config import PROJECT_ROOT
from src.backend.common.toml_cache import load_toml


class ScoringPolicy(BaseModel):
    assisted_weight: float = Field(gt=0, lt=1)
    assisted_only_cap: int = Field(ge=0, le=100)
    initial_cap: int = Field(ge=0, le=100)
    two_item_cap: int = Field(ge=0, le=100)
    three_item_cap: int = Field(ge=0, le=100)
    five_item_cap: int = Field(ge=0, le=100)
    proficient_items: int = Field(ge=5)


class PracticePolicy(BaseModel):
    focus_slots: int = Field(ge=0, le=5)
    maintenance_slots: int = Field(ge=0, le=2)
    weak_below: int = Field(ge=0, le=100)
    strong_at: int = Field(ge=0, le=100)
    cooldown_days: int = Field(ge=1)
    maintenance_days: int = Field(ge=1)
    experiment_lifetime_days: int = Field(ge=1)
    experiment_max_checks: int = Field(ge=1)
    max_open_experiments: int = Field(ge=1)
    context_chars: int = Field(ge=200)
    method_exploration_interval: int = Field(ge=2)


class ProbePolicy(BaseModel):
    question_count: int = Field(ge=1, le=10)
    minimum_questions: int = Field(ge=1, le=10)
    stale_days: int = Field(ge=1)
    candidate_limit: int = Field(ge=5, le=100)


class FlashcardPolicy(BaseModel):
    max_interval_days: int = Field(ge=1, le=3650)
    initial_ease: float = Field(ge=1.3, le=3.0)


class MisconceptionPolicy(BaseModel):
    model_assisted: bool = True
    max_model_labels: int = Field(ge=0, le=10)
    labels: dict[str, str]


class SupportPolicy(BaseModel):
    claim_seconds: int = Field(ge=30)
    feedback_items: int = Field(ge=1, le=20)
    feedback_chars: int = Field(ge=200)
    passage_chars: int = Field(ge=1000)


class LearningPolicy(BaseModel):
    version: str
    scoring: ScoringPolicy
    practice: PracticePolicy
    methods: dict[str, str]
    probes: ProbePolicy
    flashcards: FlashcardPolicy
    misconceptions: MisconceptionPolicy
    support: SupportPolicy


def load_learning_policy() -> LearningPolicy:
    raw = load_toml(PROJECT_ROOT / "configs/learning.toml")
    return LearningPolicy(
        version=raw["version"]["learning_policy_version"],
        scoring=raw["scoring"],
        practice=raw["practice"],
        methods=raw["methods"],
        probes=raw["probes"],
        flashcards=raw["flashcards"],
        misconceptions=raw["misconceptions"],
        support=raw["support"],
    )
