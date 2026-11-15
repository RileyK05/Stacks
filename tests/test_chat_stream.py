from __future__ import annotations

import asyncio
import json

import httpx
import pytest
from src.backend.common import chat_stream, provider


def test_stream_preview_hides_reasoning_and_requires_in_range_citations(monkeypatch):
    class Reply(httpx.AsyncByteStream):
        async def __aiter__(self):
            for text in (
                "<think>Private thinking [1].\n\n",
                "</think>Linear maps preserve addition [1].\n\n",
                "This has no source.\n\n",
            ):
                yield _event(choices=[{"delta": {"content": text}}])
            yield _event(choices=[{"delta": {}, "finish_reason": "stop"}])
            yield _event(
                choices=[], usage={"prompt_tokens": 33, "completion_tokens": 20}
            )
            yield b"data: [DONE]\n\n"

    transport = httpx.MockTransport(
        lambda request: httpx.Response(
            200, headers={"content-type": "text/event-stream"}, stream=Reply()
        )
    )
    client = httpx.AsyncClient
    monkeypatch.setattr(
        provider.httpx, "AsyncClient", lambda **kw: client(transport=transport, **kw)
    )

    async def run():
        control = chat_stream.ChatStream()
        control.material_count = 1
        response = await provider._request_for_chat(
            "http://test.invalid", {}, {}, 2, control
        )
        update = await asyncio.wait_for(control.events.get(), timeout=1)
        assert update == {
            "event": "preview",
            "text": "Linear maps preserve addition [1].",
        }
        assert control.events.empty()
        assert response.json()["usage"]["completion_tokens"] == 20

    asyncio.run(run())


def test_stop_cancels_the_pending_transport():
    async def run():
        control = chat_stream.ChatStream()
        started, closed = asyncio.Event(), asyncio.Event()

        async def request():
            try:
                started.set()
                await asyncio.Event().wait()
            finally:
                closed.set()

        pending = asyncio.create_task(
            asyncio.to_thread(lambda: control.request(request()))
        )
        await asyncio.wait_for(started.wait(), timeout=2)
        control.cancel()
        with pytest.raises(chat_stream.ChatCancelledError):
            await asyncio.wait_for(pending, timeout=2)
        await asyncio.wait_for(closed.wait(), timeout=2)

    asyncio.run(run())


def _event(**data):
    return ("data: " + json.dumps(data) + "\n\n").encode()
