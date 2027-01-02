"""Answers that go on when the connection that asked for them drops (ANSWER_RESUME_SECONDS).

A stream that is asked for with an ``X-Stream-Id`` is written down as it is made, each
event numbered (``id:``). Whoever lost the connection asks again with the last number it
got and is given the rest (``GET /questions/streams/{id}``). Without a reader the answer
goes on for a while, then stops.

So a closed connection no longer means "stop": that has a request of its own
(``DELETE /questions/streams/{id}``). Without the header, and for the command line and
/v1, nothing changes.

One event loop makes and reads the answers; only the registry is used from other threads.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import threading
from collections import OrderedDict, deque
from collections.abc import AsyncGenerator, Callable
from dataclasses import dataclass

logger = logging.getLogger(__name__)

# What one answer may take before it can't be picked up again (its reader still gets it).
MAX_STREAM_BYTES = 2 * 1024 * 1024
# A finished answer is kept longer than an unread one goes on: it costs nothing but its
# text, and a phone that changed networks may take a minute to notice that the
# connection it is listening to is dead.
FINISHED_SECONDS = 120.0
MAX_FINISHED_STREAMS = 64
# Ids of answers stopped before they began: Stop overtakes a question still being admitted.
MAX_STOPPED_IDS = 256


@dataclass(frozen=True)
class StreamOwner:
    """Who may pick an answer up, or stop it: the key and the workspace it was asked with."""

    key: str
    workspace: str


class AnswerStream:
    """One answer, made by a task of its own and read by one connection at a time."""

    def __init__(
        self,
        stream_id: str,
        owner: StreamOwner,
        source: AsyncGenerator[str],
        *,
        seconds: float,
        keepalive: str,
        keepalive_seconds: float,
        on_stop: Callable[[], None],
        on_close: Callable[[], None],
        on_over: Callable[[AnswerStream], None],
    ) -> None:
        self.id = stream_id
        self.owner = owner
        self.seconds = seconds
        self.ended = False
        self._over = False  # stopped: nobody is waited for
        self._source = source
        self._keepalive = keepalive
        self._keepalive_seconds = keepalive_seconds
        self._on_stop = on_stop
        self._on_close = on_close
        self._on_over = on_over
        # (number, frame), numbered from 1. What was let go of (``full``) is missing.
        self._frames: deque[tuple[int, str]] = deque()
        self._count = 0
        self._bytes = 0
        self.full = False
        self._task: asyncio.Task[None] | None = None
        self._reader: object | None = None
        self._news = asyncio.Event()
        self._timer: asyncio.TimerHandle | None = None

    def holds(self, after: int) -> bool:
        """Whether everything past ``after`` is still here."""

        if after > self._count:
            return False
        return not self.full or (bool(self._frames) and self._frames[0][0] <= after + 1)

    async def read(self, reader: object, after: int = 0) -> AsyncGenerator[str]:
        """The events past ``after``, then each new one. A later reader takes over: the
        connection before it is one the server hasn't seen break yet."""

        self._reader = reader
        self._cancel_timer()
        if self._task is None and not self.ended:
            self._task = asyncio.create_task(self._make())
            # Also when it is cancelled before its first step, which runs no ``finally``.
            self._task.add_done_callback(lambda _: self._on_close())
        self._news.set()  # the reader before this one leaves
        # Tells the client at once that this answer can be picked up again.
        yield f"id: {after}\n\n"
        try:
            while True:
                news = self._news = asyncio.Event()
                for number, frame in list(self._frames):
                    if number <= after:
                        continue
                    yield f"id: {number}\n{frame}"
                    after = number
                    if self._reader is not reader:
                        return
                if self.full:
                    while self._frames and self._frames[0][0] <= after:
                        self._frames.popleft()
                if self._reader is not reader or (self.ended and after >= self._count):
                    return
                if news.is_set():
                    continue
                try:
                    await asyncio.wait_for(news.wait(), self._keepalive_seconds)
                except TimeoutError:
                    yield self._keepalive
        finally:
            self.leave(reader)

    def leave(self, reader: object) -> None:
        """Its connection has gone: the answer waits for another, for a while."""

        if self._reader is not reader:
            return
        self._reader = None
        self._news.set()
        if self._over:
            return
        if self.full and not self.ended:
            self.stop()  # nobody could pick it up
            return
        self._wait()

    def _wait(self) -> None:
        self._cancel_timer()
        seconds = max(self.seconds, FINISHED_SECONDS) if self.ended else self.seconds
        self._timer = asyncio.get_running_loop().call_later(seconds, self._give_up)

    def _give_up(self) -> None:
        if not self.ended:
            logger.info("Nobody came back for an answer within %g s: stopped.", self.seconds)
        self.stop()

    def _cancel_timer(self) -> None:
        if self._timer is not None:
            self._timer.cancel()
            self._timer = None

    def stop(self) -> None:
        """End it now, whoever reads it."""

        self._cancel_timer()
        self._on_over(self)
        self._over = self.ended = True
        self._on_stop()  # the pipeline, at once: before its next stage
        self._news.set()
        if self._task is not None:
            self._task.cancel()
        else:
            self._on_close()

    async def stop_if_never_read(self) -> None:
        """Its connection went before the first event was sent."""

        if self._task is None and not self.ended:
            self.stop()

    async def closed(self) -> None:
        if self._task is not None:
            with contextlib.suppress(asyncio.CancelledError):
                await asyncio.wait({self._task})

    async def _make(self) -> None:
        try:
            async for frame in self._source:
                if frame != self._keepalive:  # each reader has its own
                    self._add(frame)
        finally:
            self.ended = True
            self._news.set()
            await self._source.aclose()
            if self._reader is None and not self._over:
                self._wait()

    def _add(self, frame: str) -> None:
        self._count += 1
        self._bytes += len(frame)
        self._frames.append((self._count, frame))
        self._news.set()
        if self._bytes > MAX_STREAM_BYTES and not self.full:
            self.full = True
            if self._reader is None:
                self.stop()


class AnswerStreams:
    """The answers that can be picked up again, by id."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._streams: OrderedDict[str, AnswerStream] = OrderedDict()
        self._stopped: OrderedDict[tuple[str, StreamOwner], None] = OrderedDict()

    def add(self, stream: AnswerStream) -> bool:
        """False when it can't be: its id is taken, or it was stopped before it began."""

        with self._lock:
            if self._stopped.pop((stream.id, stream.owner), False) is None:
                return False
            if stream.id in self._streams:
                return False
            self._streams[stream.id] = stream
            finished = [each.id for each in self._streams.values() if each.ended]
            for stream_id in finished[: max(0, len(finished) - MAX_FINISHED_STREAMS)]:
                del self._streams[stream_id]
            return True

    def get(self, stream_id: str, owner: StreamOwner) -> AnswerStream | None:
        with self._lock:
            stream = self._streams.get(stream_id)
        return stream if stream is not None and stream.owner == owner else None

    def forget(self, stream: AnswerStream) -> None:
        with self._lock:
            if self._streams.get(stream.id) is stream:
                del self._streams[stream.id]

    def stop(self, stream_id: str, owner: StreamOwner) -> bool:
        """Stop ``owner``'s answer; False when there is none (yet: one still being
        admitted then never becomes one that outlives its connection)."""

        stream = self.get(stream_id, owner)
        if stream is not None:
            stream.stop()
            return True
        with self._lock:
            self._stopped[(stream_id, owner)] = None
            while len(self._stopped) > MAX_STOPPED_IDS:
                self._stopped.popitem(last=False)
        return False

    async def stop_all(self) -> None:
        """The server is stopping."""

        with self._lock:
            streams = list(self._streams.values())
        for stream in streams:
            stream.stop()
        for stream in streams:
            await stream.closed()


answer_streams = AnswerStreams()
