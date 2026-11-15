"""The study assistant: chats that span every course, the notes it keeps
about the student, and what it can do (for the app to explain itself).

A turn is answered by assistant/loop.py. A provider that is down (503) or a
reached budget (402) is not recorded, so the message can simply be sent
again; anything else the assistant says, including "I couldn't", is.
"""

from __future__ import annotations

from datetime import date, datetime
from typing import Any, Literal
from uuid import UUID

from fastapi import APIRouter, BackgroundTasks, HTTPException, status
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, ConfigDict, Field, field_validator
from src.backend.api.conversations import ModelChoiceView
from src.backend.api.streaming import stream_turn
from src.backend.assistant import context, loop, repo
from src.backend.assistant.tools import TOOLS
from src.backend.common import (
    chat_stream,
    courses_repo,
    provider,
    providers,
    usage_repo,
)
from src.backend.common.db import connection

router = APIRouter(prefix="/assistant", tags=["assistant"])
MESSAGE_MAX_LENGTH = 2000


class ThreadSummaryView(BaseModel):
    thread_id: str
    title: str
    created_at: datetime
    updated_at: datetime
    message_count: int
    model_choice: ModelChoiceView | None


class StepView(BaseModel):
    tool: str
    ref: str = ""
    arg: str = ""
    summary: str
    ok: bool = True


class SourceRefView(BaseModel):
    marker: int
    chunk_id: str
    course_id: str
    course_name: str
    source_id: str
    filename: str
    label: str
    text: str


class UsageView(BaseModel):
    model_calls: int = 0
    input_tokens: int = 0
    output_tokens: int = 0
    model: str = ""
    fell_back_to_local: bool = False


class TutorHandoffView(BaseModel):
    """A course tutor's answer the assistant handed the question to. The
    citations and workspace items live with that course chat."""

    course_id: str
    course_name: str
    conversation_id: str
    message_id: str
    no_match: bool = False
    trace_id: str | None = None
    workspace_titles: list[str] = Field(default_factory=list)
    model: str = ""


class ThreadMessageView(BaseModel):
    message_id: str
    seq: int
    role: str
    text: str
    created_at: datetime
    steps: list[StepView] = Field(default_factory=list)
    sources: list[SourceRefView] = Field(default_factory=list)
    changes: list[str] = Field(default_factory=list)
    tutor: TutorHandoffView | None = None
    usage: UsageView | None = None


class ThreadView(ThreadSummaryView):
    messages: list[ThreadMessageView]


class ThreadTurnView(BaseModel):
    thread: ThreadSummaryView
    question: ThreadMessageView
    reply: ThreadMessageView


class ThreadCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")
    title: str = Field(default="", max_length=80)


class ThreadUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")
    title: str | None = Field(default=None, max_length=80)
    model_choice: ModelChoiceView | None = None


class SendAssistantMessage(BaseModel):
    model_config = ConfigDict(extra="forbid")
    text: str = Field(min_length=1, max_length=MESSAGE_MAX_LENGTH)
    bigger_model: bool = False

    @field_validator("text")
    @classmethod
    def _not_blank(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("write a message first")
        return value


class NoteView(BaseModel):
    note_id: str
    text: str
    course_id: str | None
    course_name: str | None
    origin: Literal["assistant", "student"]
    created_at: datetime


class NoteCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")
    text: str = Field(min_length=1, max_length=repo.NOTE_MAX_LENGTH)
    course_id: UUID | None = None


class NoteUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")
    text: str = Field(min_length=1, max_length=repo.NOTE_MAX_LENGTH)


class ToolView(BaseModel):
    name: str
    usage: str
    summary: str
    explain: str
    kind: Literal["reads", "material", "writes", "hands_off"]


class CapabilitiesView(BaseModel):
    tools: list[ToolView]
    max_steps: int
    max_calls_per_step: int
    max_notes: int


# --- views ----------------------------------------------------------------


def _summary_view(thread: repo.Thread) -> ThreadSummaryView:
    return ThreadSummaryView(
        thread_id=str(thread.thread_id),
        title=thread.title,
        created_at=thread.created_at,
        updated_at=thread.updated_at,
        message_count=thread.message_count,
        model_choice=(
            ModelChoiceView.model_validate(thread.model_choice)
            if thread.model_choice
            else None
        ),
    )


def _tutor_view(raw: Any) -> TutorHandoffView | None:
    if not isinstance(raw, dict) or not raw.get("course_id"):
        return None
    found = raw.get("answer")
    answer: dict[str, Any] = found if isinstance(found, dict) else {}
    titles = [
        str(item.get("title") or item.get("type") or "Workspace item")
        for item in answer.get("workspace") or []
        if isinstance(item, dict)
    ]
    return TutorHandoffView(
        course_id=str(raw["course_id"]),
        course_name=str(raw.get("course_name", "")),
        conversation_id=str(raw.get("conversation_id", "")),
        message_id=str(raw.get("message_id", "")),
        no_match=bool(raw.get("no_match")),
        trace_id=answer.get("trace_id"),
        workspace_titles=titles,
        model=str(answer.get("model") or ""),
    )


def _message_view(message: repo.ThreadMessage) -> ThreadMessageView:
    payload = message.payload
    usage = payload.get("usage")
    return ThreadMessageView(
        message_id=str(message.message_id),
        seq=message.seq,
        role=message.role,
        text=message.text,
        created_at=message.created_at,
        steps=[StepView.model_validate(s) for s in payload.get("steps") or []],
        sources=[SourceRefView.model_validate(s) for s in payload.get("sources") or []],
        changes=[str(c) for c in payload.get("changes") or []],
        tutor=_tutor_view(payload.get("tutor")),
        usage=UsageView.model_validate(usage) if isinstance(usage, dict) else None,
    )


def _note_view(note: repo.Note) -> NoteView:
    return NoteView(
        note_id=str(note.note_id),
        text=note.text,
        course_id=str(note.course_id) if note.course_id else None,
        course_name=note.course_name,
        origin=note.origin,
        created_at=note.created_at,
    )


def _require_thread(thread_id: UUID) -> repo.Thread:
    thread = repo.get_thread(thread_id)
    if thread is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "chat not found")
    return thread


# --- threads ----------------------------------------------------------------


@router.get("/threads", response_model=list[ThreadSummaryView])
def list_threads() -> list[ThreadSummaryView]:
    return [_summary_view(t) for t in repo.list_threads()]


@router.post(
    "/threads", response_model=ThreadSummaryView, status_code=status.HTTP_201_CREATED
)
def create_thread(payload: ThreadCreate) -> ThreadSummaryView:
    return _summary_view(repo.create_thread(payload.title.strip()))


@router.get("/threads/{thread_id}", response_model=ThreadView)
def get_thread(thread_id: UUID) -> ThreadView:
    thread = _require_thread(thread_id)
    with connection() as conn:
        history = repo.messages(conn, thread_id)
    return ThreadView(
        **_summary_view(thread).model_dump(),
        messages=[_message_view(m) for m in history],
    )


@router.patch("/threads/{thread_id}", response_model=ThreadSummaryView)
def update_thread(thread_id: UUID, payload: ThreadUpdate) -> ThreadSummaryView:
    current = _require_thread(thread_id)
    model_choice = current.model_choice
    if "model_choice" in payload.model_fields_set:
        model_choice = None
        if payload.model_choice is not None:
            if providers.get_connection(payload.model_choice.connection) is None:
                raise HTTPException(
                    status.HTTP_422_UNPROCESSABLE_CONTENT, "unknown connection"
                )
            model_choice = payload.model_choice.model_dump(exclude_none=True)
    title = payload.title.strip() if payload.title is not None else current.title
    updated = repo.update_thread(thread_id, title=title, model_choice=model_choice)
    assert updated is not None
    return _summary_view(updated)


@router.delete("/threads/{thread_id}", status_code=status.HTTP_204_NO_CONTENT)
def delete_thread(thread_id: UUID) -> None:
    if not repo.delete_thread(thread_id):
        raise HTTPException(status.HTTP_404_NOT_FOUND, "chat not found")


@router.post("/threads/{thread_id}/messages", response_model=ThreadTurnView)
def send_message(
    thread_id: UUID,
    payload: SendAssistantMessage,
    background: BackgroundTasks,
) -> ThreadTurnView:
    thread = _require_thread(thread_id)
    with connection() as conn:
        history = repo.messages(conn, thread_id)
    try:
        result = loop.run_turn(
            thread,
            history,
            payload.text.strip(),
            today=date.today(),
            background=background,
            bigger=payload.bigger_model,
        )
    except provider.ProviderUnavailableError as err:
        raise HTTPException(status.HTTP_503_SERVICE_UNAVAILABLE, str(err)) from err
    except usage_repo.BudgetExceededError as err:
        raise HTTPException(status.HTTP_402_PAYMENT_REQUIRED, str(err)) from err
    chat_stream.checkpoint()
    with connection() as conn:
        asked, replied = repo.add_turn(
            conn,
            thread_id,
            question=payload.text.strip(),
            answer=result.text,
            payload=result.payload,
        )
        conn.commit()
        updated = repo.load_thread(conn, thread_id)
        history = repo.messages(conn, thread_id)
    assert updated is not None
    if context.pending_summary(updated, history) is not None:
        background.add_task(context.summarize_pending, thread_id)
    return ThreadTurnView(
        thread=_summary_view(updated),
        question=_message_view(asked),
        reply=_message_view(replied),
    )


@router.post("/threads/{thread_id}/messages/stream", response_class=StreamingResponse)
async def stream_message(
    thread_id: UUID,
    payload: SendAssistantMessage,
    background: BackgroundTasks,
) -> StreamingResponse:
    return stream_turn(
        lambda: send_message(thread_id, payload, background),
        background,
        failure="The assistant could not finish that. Try again.",
    )


# --- notes --------------------------------------------------------------------


@router.get("/notes", response_model=list[NoteView])
def list_notes() -> list[NoteView]:
    return [_note_view(n) for n in repo.notes()]


@router.post("/notes", response_model=NoteView, status_code=status.HTTP_201_CREATED)
def add_note(payload: NoteCreate) -> NoteView:
    if (
        payload.course_id is not None
        and courses_repo.get_course(payload.course_id) is None
    ):
        raise HTTPException(status.HTTP_404_NOT_FOUND, "course not found")
    try:
        note = repo.add_note(
            payload.text, course_id=payload.course_id, origin="student"
        )
    except ValueError as err:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, str(err)) from err
    return _note_view(note)


@router.patch("/notes/{note_id}", response_model=NoteView)
def update_note(note_id: UUID, payload: NoteUpdate) -> NoteView:
    try:
        note = repo.update_note(note_id, payload.text)
    except ValueError as err:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, str(err)) from err
    if note is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "note not found")
    return _note_view(note)


@router.delete("/notes/{note_id}", status_code=status.HTTP_204_NO_CONTENT)
def delete_note(note_id: UUID) -> None:
    if not repo.delete_note(note_id):
        raise HTTPException(status.HTTP_404_NOT_FOUND, "note not found")


# --- what it can do -----------------------------------------------------------


@router.get("/capabilities", response_model=CapabilitiesView)
def capabilities() -> CapabilitiesView:
    """The tool registry as the app explains it: generated, so the help text
    can never describe a tool the assistant does not have."""

    def kind(name: str) -> Literal["reads", "material", "writes", "hands_off"]:
        tool = TOOLS[name]
        if tool.terminal:
            return "hands_off"
        if tool.writes:
            return "writes"
        return "material" if tool.material else "reads"

    return CapabilitiesView(
        tools=[
            ToolView(
                name=t.name,
                usage=t.usage,
                summary=t.summary,
                explain=t.explain,
                kind=kind(t.name),
            )
            for t in TOOLS.values()
        ],
        max_steps=loop.MAX_TOOL_STEPS,
        max_calls_per_step=loop.MAX_CALLS_PER_STEP,
        max_notes=repo.MAX_NOTES,
    )
