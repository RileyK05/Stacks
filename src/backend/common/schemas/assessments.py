"""What a course is graded on (migrations 026 and 027)."""

from __future__ import annotations

from datetime import date, datetime
from typing import Annotated, Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field

AssessmentKind = Literal[
    "exam",
    "quiz",
    "paper",
    "project",
    "presentation",
    "assignment",
    "participation",
    "other",
]
AssessmentOrigin = Literal["user", "syllabus", "canvas"]
# A course export has no Canvas link: Canvas rows travel as the student's.
ArchivedOrigin = Literal["user", "syllabus"]
AssessmentStatus = Literal["open", "done", "dismissed"]
DueTime = Annotated[str, Field(pattern=r"^(?:[01]\d|2[0-3]):[0-5]\d$")]
Title = Annotated[str, Field(min_length=1, max_length=200)]
Weight = Annotated[float, Field(ge=0, le=100)]
# Percent earned; above 100 allows extra credit.
Grade = Annotated[float, Field(ge=0, le=200)]


class AssessmentEvidence(BaseModel):
    """Where a derived fact was read: the source, its page, the line."""

    source_id: UUID
    label: str
    text: str


class Assessment(BaseModel):
    assessment_id: UUID
    course_id: UUID
    # "syllabus": derived and kept in step with the syllabus. "canvas":
    # follows a Canvas assignment on each sync. "user": added or edited by
    # hand, which neither changes.
    origin: AssessmentOrigin
    # Whether the syllabus lists it, so "use the syllabus again" applies.
    from_syllabus: bool
    # Whether a Canvas assignment backs it, so "use Canvas again" applies.
    from_canvas: bool
    # The Canvas assignment group ("Exams"), when Canvas backs it.
    canvas_group: str | None = None
    title: str
    kind: AssessmentKind
    due_date: date | None
    due_time: str | None
    weight: float | None
    grade: float | None
    # Whether the grade came from the Canvas gradebook; a sync updates only
    # those, never one the student typed.
    grade_from_canvas: bool = False
    status: AssessmentStatus
    evidence: list[AssessmentEvidence]
    updated_at: datetime


class UpcomingAssessment(Assessment):
    course_name: str


class Standing(BaseModel):
    """The grade so far, from the weights and the grades entered."""

    # Sum of the weights of every assessment not dismissed.
    total_weight: float
    # Sum of the weights that have a grade.
    graded_weight: float
    # Points of the final grade already earned (weight x grade).
    earned: float
    # The average over what is graded, or None before any grade.
    current_percent: float | None


class ArchivedAssessment(BaseModel):
    """One assessment in a `.course` notebook. Untouched syllabus rows are
    not exported: the importing app derives them again."""

    model_config = ConfigDict(extra="forbid")

    origin: ArchivedOrigin
    syllabus_key: Annotated[str, Field(min_length=1, max_length=200)] | None = None
    title: Title
    kind: AssessmentKind
    due_date: date | None = None
    due_time: DueTime | None = None
    weight: Weight | None = None
    grade: Grade | None = None
    status: AssessmentStatus = "open"
    evidence: list[AssessmentEvidence] = Field(default_factory=list)


class AssessmentDefinition(BaseModel):
    title: Title
    kind: AssessmentKind = "other"
    due_date: date | None = None
    due_time: DueTime | None = None
    weight: Weight | None = None


class AssessmentCreate(AssessmentDefinition):
    grade: Grade | None = None
    status: Literal["open", "done"] = "open"


class AssessmentUpdate(BaseModel):
    """Only the fields sent change; null clears a field. A change to the
    title, kind, date, time or weight makes the row hand-set."""

    title: Title | None = None
    kind: AssessmentKind | None = None
    due_date: date | None = None
    due_time: DueTime | None = None
    weight: Weight | None = None
    grade: Grade | None = None
    status: Literal["open", "done"] | None = None
