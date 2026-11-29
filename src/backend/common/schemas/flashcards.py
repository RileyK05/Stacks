from __future__ import annotations

from datetime import datetime
from typing import Literal
from uuid import UUID

from pydantic import BaseModel, Field

FlashcardRating = Literal["again", "hard", "good", "easy"]


class FlashcardCardView(BaseModel):
    card_key: str
    front: str
    back: str
    sources: list[int] = Field(default_factory=list)
    due_at: datetime
    is_new: bool = True
    interval_days: float = 0
    repetitions: int = 0
    lapses: int = 0
    ease: float = 2.5


class FlashcardQueue(BaseModel):
    artifact_id: UUID
    title: str
    due_count: int
    cards: list[FlashcardCardView]


class FlashcardReviewRequest(BaseModel):
    card_key: str = Field(min_length=1, max_length=80)
    rating: FlashcardRating


class FlashcardStateView(BaseModel):
    card_key: str
    due_at: datetime
    interval_days: float
    repetitions: int
    lapses: int
    ease: float
    last_rating: FlashcardRating
