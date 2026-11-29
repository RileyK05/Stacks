"""Saved chats: unlimited conversations per course, each with its own
model pick and source selection.

Sending a message answers it exactly like the one-off ask endpoint —
grounded, cited, gated — with the chat's context (tutor/chat.py) and
records both halves of the turn. "Nothing relevant in the material" is a
real outcome of the conversation and is recorded as the reply; a provider
that is down (503) or a reached budget (402) is not, so the question can
simply be sent again.
"""

from __future__ import annotations

from datetime import date, datetime
from uuid import UUID

from fastapi import APIRouter, BackgroundTasks, HTTPException, status
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator
from src.backend.api.deps import require_course
from src.backend.api.streaming import stream_turn
from src.backend.api.tutor import AnswerView, answer_view
from src.backend.common import (
    chat_stream,
    conversations_repo,
    provider,
    providers,
    sources_repo,
    usage_repo,
)
from src.backend.common.conversations_repo import Conversation, Message
from src.backend.common.db import connection
from src.backend.common.embeddings_config import load_embedding_policy
from src.backend.common.prompt_registry import load_prompt
from src.backend.retrieval import funnel, route
from src.backend.retrieval.config import load_retrieval_policy, load_route_policy
from src.backend.student_model import learning, research
from src.backend.tutor import answer as tutor_answer
from src.backend.tutor import chat, syllabus
from src.backend.tutor.compose import Intent, asks_for_review, classify_intent
from starlette.concurrency import run_in_threadpool

router = APIRouter(prefix="/courses/{course_id}/conversations", tags=["conversations"])


class ModelChoiceView(BaseModel):
    model_config = ConfigDict(extra="forbid")

    connection: str = Field(min_length=1, max_length=providers.CONNECTION_ID_MAX)
    model: str | None = Field(default=None, max_length=200)


class ConversationSummaryView(BaseModel):
    conversation_id: str
    title: str
    created_at: datetime
    updated_at: datetime
    message_count: int
    model_choice: ModelChoiceView | None
    # None: every source in the course.
    source_ids: list[str] | None
    # Message seq when the source selection last changed (0 = never); the
    # chat treats earlier turns as topic-only context from then on (B-02).
    scope_revised_seq: int = 0


class MessageView(BaseModel):
    message_id: str
    seq: int
    role: str
    text: str
    created_at: datetime
    # The assistant's answer as the ask endpoint returns it (citations,
    # workspace items, model...). None for the student's messages and for
    # a "nothing relevant found" reply.
    answer: AnswerView | None = None
    no_match: bool = False


class ConversationView(ConversationSummaryView):
    messages: list[MessageView]


class TurnView(BaseModel):
    conversation: ConversationSummaryView
    question: MessageView
    reply: MessageView


class ConversationCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    title: str = Field(default="", max_length=conversations_repo.TITLE_MAX_LENGTH)


class ConversationUpdate(BaseModel):
    """Only the fields sent are changed; `model_choice: null` returns the
    chat to Settings' model, `source_ids: null` to every source."""

    model_config = ConfigDict(extra="forbid")

    title: str | None = Field(
        default=None, max_length=conversations_repo.TITLE_MAX_LENGTH
    )
    model_choice: ModelChoiceView | None = None
    source_ids: list[UUID] | None = Field(default=None, max_length=1000)


class SendMessage(BaseModel):
    model_config = ConfigDict(extra="forbid")

    question: str = Field(min_length=1, max_length=2000)
    bigger_model: bool = False

    @field_validator("question")
    @classmethod
    def _not_blank(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("write a question first")
        return value


def _scope_differs(
    before: tuple[UUID, ...] | None, after: tuple[UUID, ...] | None
) -> bool:
    """Whether the selection meaningfully changed. None means every
    source, and the picker's order is not semantic, so compare as sets
    with None distinct from an empty tuple (which cannot occur: the API
    rejects an empty selection)."""
    if before is None or after is None:
        return before is not after
    return set(before) != set(after)


def _summary_view(conversation: Conversation) -> ConversationSummaryView:
    return ConversationSummaryView(
        conversation_id=str(conversation.conversation_id),
        title=conversation.title,
        created_at=conversation.created_at,
        updated_at=conversation.updated_at,
        message_count=conversation.message_count,
        model_choice=(
            ModelChoiceView.model_validate(conversation.model_choice)
            if conversation.model_choice
            else None
        ),
        source_ids=(
            [str(value) for value in conversation.source_ids]
            if conversation.source_ids is not None
            else None
        ),
        scope_revised_seq=conversation.scope_revised_seq,
    )


def _message_view(message: Message) -> MessageView:
    payload = message.payload
    answer = None
    if message.role == "assistant" and not payload.get("no_match"):
        try:
            answer = AnswerView.model_validate({**payload, "text": message.text})
        except ValidationError:
            answer = None
    return MessageView(
        message_id=str(message.message_id),
        seq=message.seq,
        role=message.role,
        text=message.text,
        created_at=message.created_at,
        answer=answer,
        no_match=bool(payload.get("no_match")),
    )


def _require_conversation(course_id: UUID, conversation_id: UUID) -> Conversation:
    require_course(course_id)
    conversation = conversations_repo.get_conversation(course_id, conversation_id)
    if conversation is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "conversation not found")
    return conversation


@router.get("", response_model=list[ConversationSummaryView])
def list_conversations(
    course_id: UUID, background: BackgroundTasks
) -> list[ConversationSummaryView]:
    require_course(course_id)
    with connection() as conn:
        if funnel.has_searchable_passages(conn, course_id, None):
            background.add_task(provider.prepare_search_encoder)
    return [_summary_view(c) for c in conversations_repo.list_conversations(course_id)]


@router.post(
    "", response_model=ConversationSummaryView, status_code=status.HTTP_201_CREATED
)
def create_conversation(
    course_id: UUID, payload: ConversationCreate
) -> ConversationSummaryView:
    require_course(course_id)
    return _summary_view(conversations_repo.create(course_id, payload.title))


@router.get("/{conversation_id}", response_model=ConversationView)
def get_conversation(
    course_id: UUID, conversation_id: UUID, background: BackgroundTasks
) -> ConversationView:
    conversation = _require_conversation(course_id, conversation_id)
    with connection() as conn:
        history = conversations_repo.messages(conn, conversation_id)
        searchable = funnel.has_searchable_passages(
            conn, course_id, conversation.source_ids
        )
    if searchable:
        background.add_task(provider.prepare_search_encoder)
    return ConversationView(
        **_summary_view(conversation).model_dump(),
        messages=[_message_view(m) for m in history],
    )


@router.patch("/{conversation_id}", response_model=ConversationSummaryView)
def update_conversation(
    course_id: UUID, conversation_id: UUID, payload: ConversationUpdate
) -> ConversationSummaryView:
    current = _require_conversation(course_id, conversation_id)
    sent = payload.model_fields_set
    model_choice = current.model_choice
    if "model_choice" in sent:
        model_choice = None
        if payload.model_choice is not None:
            if providers.get_connection(payload.model_choice.connection) is None:
                raise HTTPException(
                    status.HTTP_422_UNPROCESSABLE_CONTENT, "unknown connection"
                )
            model_choice = payload.model_choice.model_dump(exclude_none=True)
    source_ids = current.source_ids
    scope_changed = False
    if "source_ids" in sent:
        source_ids = None
        if payload.source_ids is not None:
            if not payload.source_ids:
                raise HTTPException(
                    status.HTTP_422_UNPROCESSABLE_CONTENT,
                    "choose at least one source",
                )
            known = {s.source_id for s in sources_repo.list_sources(course_id)}
            if not set(payload.source_ids) <= known:
                raise HTTPException(
                    status.HTTP_422_UNPROCESSABLE_CONTENT,
                    "a chosen source is not in this course",
                )
            source_ids = tuple(dict.fromkeys(payload.source_ids))
        scope_changed = _scope_differs(current.source_ids, source_ids)
    updated = conversations_repo.update(
        course_id,
        conversation_id,
        title=payload.title if payload.title is not None else current.title,
        model_choice=model_choice,
        source_ids=source_ids,
        scope_changed=scope_changed,
    )
    assert updated is not None
    return _summary_view(updated)


@router.delete("/{conversation_id}", status_code=status.HTTP_204_NO_CONTENT)
def delete_conversation(course_id: UUID, conversation_id: UUID) -> None:
    require_course(course_id)
    if not conversations_repo.delete(course_id, conversation_id):
        raise HTTPException(status.HTTP_404_NOT_FOUND, "conversation not found")


@router.post("/{conversation_id}/messages", response_model=TurnView)
def send_message(
    course_id: UUID,
    conversation_id: UUID,
    payload: SendMessage,
    background: BackgroundTasks,
) -> TurnView:
    conversation = _require_conversation(course_id, conversation_id)
    with connection() as conn:
        history = conversations_repo.messages(conn, conversation_id)
        names = route.source_names(conn, course_id)
    context = chat.context_for(conversation, history)
    search = chat.retrieval_query(payload.question, context, names)
    overview = chat.wants_overview(payload.question, context)
    asked_weeks = route.parse_addresses(payload.question, load_route_policy()).weeks
    schedule: list[syllabus.Week] = []
    if syllabus.about_schedule(payload.question, asked_weeks):
        with connection() as conn:
            schedule = syllabus.course_schedule(conn, course_id)
    calendar = syllabus.calendar_note(schedule, payload.question, date.today())
    coverage = (
        syllabus.missing_note(schedule, payload.question, asked_weeks)
        if syllabus.wants_coverage(payload.question)
        else ""
    )
    source_ids = conversation.source_ids
    if overview and source_ids is None:
        # "Practice test for exam 1": that exam's readings, not every file
        # (the syllabus's exam rules, or readings for later weeks).
        exam_readings = syllabus.exam_sources(schedule, payload.question)
        if exam_readings:
            source_ids = exam_readings
    review = ""
    review_note = ""
    if asks_for_review(payload.question):
        # "Quiz me on what I got wrong": search and teach the ideas behind the
        # student's missed practice, which the tutor otherwise cannot see.
        with connection() as conn:
            missed = learning.missed_practice(conn, course_id)
        review = chat.review_material(missed)
        review_note = load_prompt("practice_review")
        if missed:
            search, overview = chat.review_search(missed), False
    choice = (
        providers.ProviderChoice.model_validate(conversation.model_choice)
        if conversation.model_choice
        else None
    )
    try:
        with connection() as conn:
            try:
                result = tutor_answer.answer_question(
                    conn,
                    course_id,
                    payload.question,
                    load_retrieval_policy(),
                    embedding_model=load_embedding_policy().model,
                    bigger=payload.bigger_model,
                    choice=choice,
                    conversation="\n\n".join(
                        part for part in (context.render(), review) if part
                    ),
                    teaching_trace_ids=context.teaching_trace_ids,
                    scope_note="\n\n".join(
                        part
                        for part in (context.scope_note(), review_note, calendar)
                        if part
                    ),
                    source_ids=source_ids,
                    search_query=search,
                    overview=overview,
                )
            except tutor_answer.NothingRelevantFoundError as err:
                chat_stream.checkpoint()
                asked, replied = conversations_repo.add_turn(
                    conn,
                    conversation_id,
                    question=payload.question,
                    answer=f"{err}\n\n{coverage}" if coverage else str(err),
                    trace_id=None,
                    payload={"no_match": True},
                )
            else:
                chat_stream.checkpoint()
                view = answer_view(result, bigger=payload.bigger_model)
                if coverage:
                    # Computed from the syllabus and the uploads, not generated:
                    # what the student cannot study here for this exam or week.
                    view.text = f"{view.text}\n\n{coverage}"
                asked, replied = conversations_repo.add_turn(
                    conn,
                    conversation_id,
                    question=payload.question,
                    answer=view.text,
                    trace_id=result.trace_id,
                    payload=view.model_dump(mode="json", exclude={"text"}),
                )
            chat_stream.checkpoint()
            conn.commit()
            history = conversations_repo.messages(conn, conversation_id)
            updated = conversations_repo.load(conn, course_id, conversation_id)
    except provider.ProviderUnavailableError as err:
        raise HTTPException(status.HTTP_503_SERVICE_UNAVAILABLE, str(err)) from err
    except usage_repo.BudgetExceededError as err:
        raise HTTPException(status.HTTP_402_PAYMENT_REQUIRED, str(err)) from err
    assert updated is not None
    pending = chat.pending_summary(updated, history)
    if (
        replied.trace_id is not None
        and classify_intent(payload.question) is not Intent.MIND_MAP
    ):
        background.add_task(
            research.inspect_exchange,
            course_id,
            asked.message_id,
            payload.question,
            replied.text,
            tuple(UUID(cid) for cid in replied.payload.get("chunk_ids", [])),
            choice,
        )
    if pending is not None:
        background.add_task(chat.summarize_pending, course_id, conversation_id)
    return TurnView(
        conversation=_summary_view(updated),
        question=_message_view(asked),
        reply=_message_view(replied),
    )


@router.post("/{conversation_id}/messages/stream", response_class=StreamingResponse)
async def stream_message(
    course_id: UUID,
    conversation_id: UUID,
    payload: SendMessage,
    background: BackgroundTasks,
) -> StreamingResponse:
    # Check the chat before the stream starts: once it does, the status is
    # already 200 and a missing (or another owner's) chat could only be an
    # error event, not the 404 it is.
    await run_in_threadpool(_require_conversation, course_id, conversation_id)
    return stream_turn(
        lambda: send_message(course_id, conversation_id, payload, background),
        background,
    )
