"""The model proxy: a desktop's "Stacks account" connection (security rule 11).

`POST /api/proxy/v1/chat/completions` speaks the OpenAI chat-completions
shape a desktop already sends (`provider.request_body`), so the desktop's
own call path works unchanged. The server then decides everything that
costs money:

- the request names a **task** (`X-Stacks-Task` header or a `task` field)
  from the known generation tasks, and anything else is refused;
- the **model is chosen by the account's tier**, and the request's `model`
  field is ignored;
- output is **capped per task** (`configs/tiers.toml` [output_caps]);
- calls are **rate limited** per account and per client IP;
- the budget is **checked before** and the call **recorded after**, through the
  same `provider.generate` path the web edition's own calls take (routing,
  metering, the breaker);
- a refusal for budget answers **429**, which the desktop's existing
  rate-limit fallback turns into its own key or local model.

V1 answers in one piece. A request with `stream: true` gets the same text
as a single stream chunk.
"""

from __future__ import annotations

import base64
import json
import time
import uuid
from collections.abc import Iterator
from typing import Any

from fastapi import APIRouter, HTTPException, Request, status
from fastapi.responses import JSONResponse, StreamingResponse
from src.backend.common import generation, provider
from src.backend.common.schemas.base import KNOWN_GENERATION_TASKS
from src.backend.common.usage_repo import BudgetExceededError
from src.backend.editions.web.config import load_auth, load_tiers
from src.backend.editions.web.identity import limit
from src.backend.ports.actor import bound

router = APIRouter(prefix="/proxy/v1", tags=["proxy"])
TASK_HEADER = "X-Stacks-Task"


def _prompt_and_images(messages: Any) -> tuple[str, list[bytes]]:
    if not isinstance(messages, list) or not messages:
        raise HTTPException(
            status.HTTP_422_UNPROCESSABLE_CONTENT, "messages are required"
        )
    content = messages[-1].get("content") if isinstance(messages[-1], dict) else None
    if isinstance(content, str):
        return content, []
    if not isinstance(content, list):
        raise HTTPException(
            status.HTTP_422_UNPROCESSABLE_CONTENT, "unsupported message"
        )
    texts, images = [], []
    for part in content:
        if not isinstance(part, dict):
            continue
        if part.get("type") == "text":
            texts.append(str(part.get("text", "")))
        elif part.get("type") == "image_url":
            url = str((part.get("image_url") or {}).get("url", ""))
            prefix = "data:image/png;base64,"
            if not url.startswith(prefix):
                raise HTTPException(
                    status.HTTP_422_UNPROCESSABLE_CONTENT, "images must be inline PNG"
                )
            images.append(base64.b64decode(url[len(prefix) :]))
    return "\n".join(texts), images


def _schema(body: dict[str, Any]) -> dict[str, Any] | None:
    response_format = body.get("response_format")
    if not isinstance(response_format, dict):
        return None
    schema = (response_format.get("json_schema") or {}).get("schema")
    return schema if isinstance(schema, dict) else None


@router.post("/chat/completions")
async def chat_completions(request: Request) -> Any:
    actor = bound()
    limit(
        request,
        "proxy",
        load_auth().rate_limits.proxy_per_minute,
        str(actor.owner_id) if actor else None,
    )
    try:
        body = await request.json()
    except json.JSONDecodeError as err:
        raise HTTPException(
            status.HTTP_422_UNPROCESSABLE_CONTENT, "invalid JSON"
        ) from err
    if not isinstance(body, dict):
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, "invalid request")
    task = request.headers.get(TASK_HEADER) or body.get("task")
    if task not in KNOWN_GENERATION_TASKS:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, "unknown task")
    prompt, images = _prompt_and_images(body.get("messages"))
    schema = _schema(body)
    cap = load_tiers().output_cap(task)

    def call() -> provider.GenerationResult:
        with generation.output_cap(cap):
            return provider.generate(
                task, prompt, images=images or None, response_schema=schema
            )

    from starlette.concurrency import run_in_threadpool

    try:
        result = await run_in_threadpool(call)
    except BudgetExceededError as err:
        return JSONResponse(
            {"error": {"type": "rate_limit_exceeded", "message": str(err)}},
            status_code=status.HTTP_429_TOO_MANY_REQUESTS,
        )
    except provider.ProviderUnavailableError as err:
        raise HTTPException(status.HTTP_503_SERVICE_UNAVAILABLE, str(err)) from err
    completion = {
        "id": f"stacks-{uuid.uuid4().hex}",
        "object": "chat.completion",
        "created": int(time.time()),
        "model": "stacks",
        "choices": [
            {
                "index": 0,
                "message": {"role": "assistant", "content": result.text},
                "finish_reason": "stop",
            }
        ],
        "usage": {
            "prompt_tokens": result.input_tokens,
            "completion_tokens": result.output_tokens,
            "total_tokens": result.input_tokens + result.output_tokens,
        },
    }
    if body.get("stream"):
        chunk = {
            "id": completion["id"],
            "object": "chat.completion.chunk",
            "choices": [
                {"index": 0, "delta": {"content": result.text}, "finish_reason": "stop"}
            ],
            "usage": completion["usage"],
        }

        def events() -> Iterator[str]:
            yield f"data: {json.dumps(chunk)}\n\n"
            yield "data: [DONE]\n\n"

        return StreamingResponse(events(), media_type="text/event-stream")
    return completion
