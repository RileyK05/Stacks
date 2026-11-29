from __future__ import annotations

from datetime import date
from typing import Literal
from uuid import UUID

from pydantic import BaseModel, Field


class StudyAction(BaseModel):
    label: str
    href: str


class StudyQueueItem(BaseModel):
    kind: Literal[
        "assessment", "probe", "review", "reading", "experiment", "flashcards"
    ]
    course_id: UUID
    course_name: str
    title: str
    reason: str
    action: StudyAction
    due_date: date | None = None


class StudyQueue(BaseModel):
    generated_for: date
    days: int
    items: list[StudyQueueItem] = Field(default_factory=list)
