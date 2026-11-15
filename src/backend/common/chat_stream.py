"""Cancellation and progress for a desktop chat request."""

from __future__ import annotations

import asyncio
import re
from collections.abc import Coroutine, Iterator
from concurrent.futures import CancelledError, Future
from contextlib import contextmanager
from contextvars import ContextVar
from threading import Event, Lock
from typing import Any

from src.backend.common.citations import cited_numbers


class ChatCancelledError(RuntimeError):
    pass


class ChatStream:
    def __init__(self) -> None:
        self.loop = asyncio.get_running_loop()
        self.events: asyncio.Queue[dict[str, Any]] = asyncio.Queue()
        self.cancelled = Event()
        self._lock = Lock()
        self._request: Future[Any] | None = None
        self.material_count = 0
        self._preview = ""

    def emit(self, kind: str, **data: Any) -> None:
        if not self.cancelled.is_set():
            self.loop.call_soon_threadsafe(
                self.events.put_nowait, {"event": kind, **data}
            )

    def check(self) -> None:
        if self.cancelled.is_set():
            raise ChatCancelledError

    def request[T](self, send: Coroutine[Any, Any, T]) -> T:
        with self._lock:
            if self.cancelled.is_set():
                send.close()
                raise ChatCancelledError
            future = asyncio.run_coroutine_threadsafe(send, self.loop)
            self._request = future
        try:
            return future.result()
        except CancelledError as err:
            raise ChatCancelledError from err
        finally:
            with self._lock:
                self._request = None

    def cancel(self) -> None:
        with self._lock:
            self.cancelled.set()
            if self._request is not None:
                self._request.cancel()

    def reset_preview(self) -> None:
        if self._preview:
            self._preview = ""
            self.emit("preview", text="")

    def preview(self, text: str) -> None:
        if (
            not self.material_count
            or not text
            or "<<<" in text
            or "```" in text
            or "~~~" in text
        ):
            return
        paragraphs = re.split(r"\n\s*\n", text)[:-1]
        eligible = []
        for paragraph in paragraphs:
            markers = cited_numbers(paragraph)
            if not markers or min(markers) < 1 or max(markers) > self.material_count:
                break
            eligible.append(paragraph)
        visible = "\n\n".join(eligible).strip()
        if visible and visible != self._preview:
            self._preview = visible
            self.emit("preview", text=visible)


_ACTIVE: ContextVar[ChatStream | None] = ContextVar("chat_stream", default=None)


def active() -> ChatStream | None:
    return _ACTIVE.get()


@contextmanager
def bind(stream: ChatStream) -> Iterator[None]:
    token = _ACTIVE.set(stream)
    try:
        yield
    finally:
        _ACTIVE.reset(token)


def checkpoint(phase: str | None = None) -> None:
    if (stream := active()) is not None:
        stream.check()
        if phase is not None:
            stream.emit("phase", phase=phase)


@contextmanager
def preview_material(count: int) -> Iterator[None]:
    stream = active()
    if stream is None:
        yield
        return
    previous = stream.material_count
    stream.material_count = count
    try:
        yield
    finally:
        stream.material_count = previous
