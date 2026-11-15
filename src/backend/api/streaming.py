"""A chat turn as a stream of NDJSON events: phase / step / preview while it
runs, then one `done` (with the saved turn) or one `error`.

The work runs in a thread bound to a ChatStream, so a closed connection
cancels the model request in flight. A blank line every second keeps
proxies and the webview from timing the stream out.
"""

from __future__ import annotations

import asyncio
import json
import logging
from collections.abc import AsyncIterator, Callable

from fastapi import BackgroundTasks, HTTPException
from fastapi.responses import StreamingResponse
from pydantic import BaseModel
from src.backend.common import chat_stream

logger = logging.getLogger(__name__)
HEARTBEAT_SECONDS = 1.0


def stream_turn(
    produce: Callable[[], BaseModel],
    background: BackgroundTasks,
    *,
    failure: str = "The chat request failed. Try again.",
) -> StreamingResponse:
    """Call from an async endpoint: the stream needs the running loop."""
    control = chat_stream.ChatStream()

    def run() -> None:
        with chat_stream.bind(control):
            try:
                chat_stream.checkpoint("preparing")
                result = produce()
                control.emit("done", turn=result.model_dump(mode="json"))
            except chat_stream.ChatCancelledError:
                return
            except HTTPException as err:
                control.emit("error", status=err.status_code, detail=err.detail)
            except Exception:
                logger.exception("chat request failed")
                control.emit("error", status=500, detail=failure)

    async def events() -> AsyncIterator[str]:
        worker = asyncio.create_task(asyncio.to_thread(run))
        try:
            while True:
                try:
                    event = await asyncio.wait_for(
                        control.events.get(), timeout=HEARTBEAT_SECONDS
                    )
                except TimeoutError:
                    # A worker that ended without a final event (cancelled,
                    # or killed by something run() does not catch) would
                    # otherwise keep this stream open on heartbeats forever.
                    if worker.done() and control.events.empty():
                        break
                    yield "\n"
                    continue
                yield json.dumps(event, ensure_ascii=False) + "\n"
                if event["event"] in ("done", "error"):
                    break
        finally:
            control.cancel()
            worker.cancel()

    return StreamingResponse(
        events(),
        media_type="application/x-ndjson",
        background=background,
        headers={"Cache-Control": "no-store"},
    )
