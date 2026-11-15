"""Collaborative browser routes: inspect, clip to sources, connect work, and step."""

from __future__ import annotations

from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, status
from src.backend.api.deps import require_course
from src.backend.api.sources import SourceUploadView
from src.backend.browser.service import (
    BrowserClipRequest,
    BrowserConnectWorkRequest,
    BrowserFetchError,
    BrowserInspectRequest,
    BrowserService,
    BrowserSnapshot,
    BrowserStepRequest,
    BrowserStepResponse,
    BrowserUrlError,
    browser_service,
)
from src.backend.common import provider, sources_repo, storage, usage_repo, work_repo
from src.backend.common.schemas.work import WorkSession

router = APIRouter(prefix="/courses/{course_id}/browser", tags=["browser"])


@router.post("/inspect", response_model=BrowserSnapshot)
def inspect_browser_page(
    course_id: UUID,
    request: BrowserInspectRequest,
    service: Annotated[BrowserService, Depends(browser_service)],
) -> BrowserSnapshot:
    require_course(course_id)
    try:
        return service.inspect(request)
    except BrowserUrlError as err:
        raise HTTPException(400, str(err)) from err
    except BrowserFetchError as err:
        raise HTTPException(502, str(err)) from err


@router.post(
    "/clip",
    response_model=SourceUploadView,
    status_code=status.HTTP_201_CREATED,
)
def clip_browser_source(
    course_id: UUID,
    request: BrowserClipRequest,
    service: Annotated[BrowserService, Depends(browser_service)],
) -> SourceUploadView:
    require_course(course_id)
    try:
        return service.clip_to_sources(course_id, request)
    except BrowserUrlError as err:
        raise HTTPException(400, str(err)) from err
    except BrowserFetchError as err:
        raise HTTPException(502, str(err)) from err
    except sources_repo.DuplicateSourceError as err:
        raise HTTPException(
            409, f"source content already uploaded as {err.source_id}"
        ) from err
    except storage.EmptyUploadError as err:
        raise HTTPException(400, str(err)) from err
    except storage.RawUploadLimitExceededError as err:
        raise HTTPException(413, str(err)) from err


@router.post("/connect-work", response_model=WorkSession)
def connect_browser_work(
    course_id: UUID,
    request: BrowserConnectWorkRequest,
    service: Annotated[BrowserService, Depends(browser_service)],
) -> WorkSession:
    require_course(course_id)
    try:
        return service.connect_work(course_id, request)
    except work_repo.WorkNotFoundError as err:
        raise HTTPException(404, str(err)) from err
    except work_repo.WorkConflictError as err:
        raise HTTPException(409, str(err)) from err
    except ValueError as err:
        raise HTTPException(422, str(err)) from err


@router.post("/step", response_model=BrowserStepResponse)
def step_browser_agent(
    course_id: UUID,
    request: BrowserStepRequest,
    service: Annotated[BrowserService, Depends(browser_service)],
) -> BrowserStepResponse:
    require_course(course_id)
    try:
        return service.step(course_id, request)
    except BrowserUrlError as err:
        raise HTTPException(400, str(err)) from err
    except BrowserFetchError as err:
        raise HTTPException(502, str(err)) from err
    except provider.ProviderUnavailableError as err:
        raise HTTPException(503, str(err)) from err
    except usage_repo.BudgetExceededError as err:
        raise HTTPException(402, str(err)) from err
