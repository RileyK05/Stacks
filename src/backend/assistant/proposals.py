"""Approval cards: a write call the assistant made that waits for the student.

A proposal is stored in the reply's payload, so it lives and dies with the
chat and needs no table. It keeps the call (tool, ref, arg) and what each
handle in it named (kind + id), because handles are minted per turn: when
the student approves next week, `c1` is looked up again by id, and a course
that was deleted meanwhile is an error on the card, not a write somewhere
else.

The card's title comes from the tool's own `describe`, which also checks the
call, so a call that could never run is an error the model sees and fixes,
never a card the student approves to no effect.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date
from typing import Any, Literal
from uuid import UUID, uuid4

from fastapi import BackgroundTasks
from src.backend.assistant import repo
from src.backend.assistant.handles import Handles
from src.backend.assistant.tools import (
    TOOLS,
    Call,
    CourseInfo,
    MaterialInfo,
    Observation,
    ToolContext,
    ToolError,
)
from src.backend.common import artifacts_repo, courses_repo
from src.backend.common.providers import ProviderChoice

Status = Literal["pending", "running", "approved", "skipped", "failed"]


def propose(ctx: ToolContext, call: Call) -> dict[str, Any]:
    """The stored card for `call`. Raises ToolError when the call is wrong."""
    tool = TOOLS[call.tool]
    if not tool.writes or tool.describe is None:
        raise ToolError(f"{call.tool} does not change anything; just call it")
    title = tool.describe(ctx, call)
    ref = ctx.handles.resolve(call.ref) if call.ref.strip() else ""
    binding: dict[str, str] | None = None
    if ref:
        found = ctx.handles.key_of(ref)
        if found is None:
            raise ToolError(f"{call.ref} is not a handle you were shown")
        kind, key = found
        binding = {"kind": kind, "id": str(key)}
        material = ctx.handles.get(ref, "material")
        if isinstance(material, MaterialInfo):
            binding["course_id"] = str(material.course_id)
    return {
        "proposal_id": str(uuid4()),
        "tool": call.tool,
        "ref": ref,
        "arg": call.arg,
        "title": title,
        "binding": binding,
        "status": "pending",
        "result": "",
    }


def _rebind(handles: Handles, binding: dict[str, str] | None) -> str:
    """Mint a handle for what the card named, as it is now."""
    if not binding:
        return ""
    kind, key = binding.get("kind"), UUID(binding["id"])
    if kind == "course":
        course = courses_repo.get_course(key)
        if course is None:
            raise ToolError("that course is no longer here")
        return handles.add("course", key, CourseInfo(key, course.name))
    if kind == "note":
        note = next((n for n in repo.notes() if n.note_id == key), None)
        if note is None:
            raise ToolError("that note was already deleted")
        return handles.add("note", key, note)
    if kind == "material":
        course_id = UUID(binding["course_id"])
        artifact = artifacts_repo.get_artifact(course_id, key)
        if artifact is None:
            raise ToolError("that material is no longer saved")
        info = MaterialInfo(course_id, key, artifact.title, artifact.kind)
        return handles.add("material", key, info)
    raise ToolError("this card can no longer run")


def run(
    proposal: dict[str, Any],
    *,
    thread: repo.Thread,
    arg: str | None,
    background: BackgroundTasks,
) -> Observation:
    """Carry out an approved card, with the student's edit of `arg` if any.
    Raises ToolError when it cannot run; 402/503 provider errors propagate
    so the card stays pending and can be approved again."""
    tool = TOOLS.get(str(proposal.get("tool")))
    if tool is None or not tool.writes:
        raise ToolError("this card can no longer run")
    handles = Handles()
    ref = _rebind(handles, proposal.get("binding"))
    ctx = ToolContext(
        handles=handles,
        today=date.today(),
        thread_id=thread.thread_id,
        choice=(
            ProviderChoice.model_validate(thread.model_choice)
            if thread.model_choice
            else None
        ),
        background=background,
    )
    call = Call(tool.name, ref, proposal.get("arg", "") if arg is None else arg)
    return tool.run(ctx, call)


@dataclass(frozen=True)
class Located:
    message: repo.ThreadMessage
    index: int

    @property
    def proposal(self) -> dict[str, Any]:
        proposal: dict[str, Any] = self.message.payload["proposals"][self.index]
        return proposal


def locate(message: repo.ThreadMessage | None, proposal_id: str) -> Located | None:
    if message is None or message.role != "assistant":
        return None
    for index, item in enumerate(message.payload.get("proposals") or []):
        if isinstance(item, dict) and item.get("proposal_id") == proposal_id:
            return Located(message, index)
    return None
