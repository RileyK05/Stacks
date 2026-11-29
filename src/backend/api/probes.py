"""Cold probes: create or resume the course's short diagnostic quiz."""

from __future__ import annotations

from uuid import UUID

from fastapi import APIRouter, HTTPException
from src.backend.api.deps import require_course
from src.backend.common import provider, usage_repo
from src.backend.common.db import connection
from src.backend.common.schemas.probes import ProbeState
from src.backend.student_model import probes

router = APIRouter(prefix="/courses/{course_id}/probes", tags=["probes"])


@router.get("/latest", response_model=ProbeState)
def latest_probe(course_id: UUID) -> ProbeState:
    require_course(course_id)
    with connection() as conn:
        state = probes.state(conn, course_id)
    if state is None:
        raise HTTPException(404, "no cold probe yet")
    return state


@router.get("/{probe_id}", response_model=ProbeState)
def get_probe(course_id: UUID, probe_id: UUID) -> ProbeState:
    require_course(course_id)
    with connection() as conn:
        state = probes.state(conn, course_id, probe_id)
    if state is None:
        raise HTTPException(404, "cold probe not found")
    return state


@router.post("", response_model=ProbeState)
def start_probe(course_id: UUID) -> ProbeState:
    """Resume the unfinished probe, or build a new one from weak targets."""
    require_course(course_id)
    try:
        with connection() as conn:
            existing = probes.open_probe(conn, course_id)
            if existing is not None:
                return existing
            plan = probes.plan(conn, course_id)
        draft = probes.draft(plan, course_id=course_id)
    except probes.ProbeError as err:
        raise HTTPException(422, str(err)) from err
    except provider.ProviderUnavailableError as err:
        raise HTTPException(503, str(err)) from err
    except usage_repo.BudgetExceededError as err:
        raise HTTPException(402, str(err)) from err
    with connection() as conn:
        try:
            probe_id, _ = probes.save(conn, course_id, plan, draft)
        except ValueError as err:
            conn.rollback()
            raise HTTPException(422, str(err)) from err
        conn.commit()
        state = probes.state(conn, course_id, probe_id)
    if state is None:
        raise HTTPException(500, "the cold probe was saved but could not be read back")
    return state
