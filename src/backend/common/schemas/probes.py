from __future__ import annotations

from datetime import datetime
from typing import Literal
from uuid import UUID

from pydantic import BaseModel, Field
from src.backend.common.schemas.learning import (
    Capability,
    PracticeRun,
    PracticeSuite,
)


class ProbeTarget(BaseModel):
    topic: str = Field(min_length=1, max_length=200)
    capability: Capability
    reason: str = Field(default="", max_length=300)


class ProbeView(BaseModel):
    probe_id: UUID
    course_id: UUID
    suite_id: UUID
    status: Literal["ready", "completed"]
    targets: list[ProbeTarget] = Field(default_factory=list)
    run_id: UUID | None = None
    created_at: datetime
    completed_at: datetime | None = None


class ProbeState(BaseModel):
    probe: ProbeView
    suite: PracticeSuite
    latest_run: PracticeRun | None = None
