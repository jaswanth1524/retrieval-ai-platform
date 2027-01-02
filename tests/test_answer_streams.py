"""A streamed answer outlives its connection (api/answer_streams.py), over real sockets."""

from __future__ import annotations

import asyncio
import json
import threading
import time
from collections.abc import AsyncGenerator, Callable, Iterator, Sequence
from contextlib import contextmanager
from pathlib import Path
from typing import Any
from uuid import uuid4

import httpx
import pytest
import uvicorn
from qdrant_client import QdrantClient

from api import answer_streams as module
from api.admission import QuestionSlots
from api.answer_streams import AnswerStream, AnswerStreams, StreamOwner
from api.dependencies import clear_dependency_caches, get_generator, get_question_slots
from api.generation import ChatMessage
from api.settings import AppSettings
from tests.helpers.keys import ALICE, BOB, keys_file
from tests.routes_http.support import hermetic_app, make_settings

QUESTION = {"question": "What is alpha?", "use_cache": False}
PARTS = ["Alpha is ", "documented ", "in the guide ", "[1]."]


class GatedGenerator:
    """Writes the answer's first part, and each next one when told to."""

    def __init__(self) -> None:
        self.gate = threading.Semaphore(0)
        self.started = threading.Event()
        self.closed = threading.Event()

    def complete(self, messages: Sequence[ChatMessage], settings: AppSettings) -> str:
        return "".join(PARTS)

    def stream(self, messages: Sequence[ChatMessage], settings: AppSettings) -> Iterator[str]:
        try:
            for index, part in enumerate(PARTS):
                if index:
                    assert self.gate.acquire(timeout=20)
                yield part
                self.started.set()
        finally:
            self.closed.set()

    def finish(self) -> None:
        self.gate.release(len(PARTS))


class Served:
    def __init__(self, url: str, generator: GatedGenerator, active: Callable[[], int]) -> None:
        self.url = url
        self.generator = generator
        self.active = active
        self.id = str(uuid4())

    def ask(self, headers: dict[str, str] | None = None, number: bool = True) -> Any:
        return httpx.stream(
            "POST",
            f"{self.url}/questions/stream",
            json=QUESTION,
            headers={**({"X-Stream-Id": self.id} if number else {}), **(headers or {})},
            timeout=20,
        )

    def resume(self, after: int, headers: dict[str, str] | None = None) -> httpx.Response:
        return httpx.get(
            f"{self.url}/questions/streams/{self.id}",
            params={"after": after},
            headers=headers,
            timeout=20,
        )

    def stop(self, headers: dict[str, str] | None = None) -> httpx.Response:
        return httpx.delete(f"{self.url}/questions/streams/{self.id}", headers=headers)


@contextmanager
def served(headers: dict[str, str] | None = None, **overrides: Any) -> Iterator[Served]:
    clear_dependency_caches()
    settings = make_settings(**overrides)
    generator = GatedGenerator()
    app = hermetic_app(settings, QdrantClient(":memory:"))
    app.dependency_overrides[get_generator] = lambda: generator
    # This server's own: the gauge also counts what other tests in the process left taken.
    slots = QuestionSlots(settings.max_concurrent_questions)
    app.dependency_overrides[get_question_slots] = lambda: slots
    places = slots._semaphore
    assert places is not None
    server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=0, log_level="warning"))
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    try:
        wait_until(lambda: server.started)
        url = f"http://127.0.0.1:{server.servers[0].sockets[0].getsockname()[1]}"
        job = httpx.post(
            f"{url}/documents",
            files={"file": ("alpha.txt", b"alpha is documented in the guide", "text/plain")},
            headers=headers,
        ).json()["job_id"]
        wait_until(
            lambda: (
                httpx.get(f"{url}/documents/jobs/{job}", headers=headers).json()["state"] == "done"
            )
        )
        yield Served(url, generator, lambda: settings.max_concurrent_questions - places._value)
    finally:
        generator.finish()
        server.should_exit = True
        thread.join(timeout=20)
        clear_dependency_caches()


def wait_until(ready: Callable[[], bool], seconds: float = 10) -> None:
    end = time.monotonic() + seconds
    while not ready():
        assert time.monotonic() < end, "it never happened"
        time.sleep(0.01)


def events(lines: Sequence[str]) -> list[tuple[int, dict[str, Any]]]:
    """(number, event) of each frame in ``lines``."""

    found, number = [], 0
    for line in lines:
        if line.startswith("id: "):
            number = int(line[4:])
        elif line.startswith("data: "):
            found.append((number, json.loads(line[6:])))
    return found


def until_text(response: httpx.Response) -> list[str]:
    """Read up to the answer's first words, and no further."""

    lines: list[str] = []
    for line in response.iter_lines():
        lines.append(line)
        if line.startswith("data: ") and json.loads(line[6:])["type"] == "delta":
            return lines
    raise AssertionError("the answer never started")


def test_the_rest_of_an_answer_comes_after_a_dropped_connection() -> None:
    with served() as server:
        with server.ask() as response:
            assert response.headers["X-Resume-Seconds"] == "30"
            first = events(until_text(response))
        server.generator.finish()
        rest = events(server.resume(first[-1][0]).text.splitlines())

        numbers = [number for number, _ in first + rest]
        assert numbers == list(range(1, len(numbers) + 1))
        text = "".join(event["text"] for _, event in first + rest if event["type"] == "delta")
        assert text == "".join(PARTS)
        assert rest[-1][1]["type"] == "done"
        # Finished, it can be had again: the connection may have died at the last word.
        assert events(server.resume(0).text.splitlines()) == first + rest


def test_an_answer_nobody_comes_back_for_stops() -> None:
    with served(answer_resume_seconds=0.3) as server:
        with server.ask() as response:
            until_text(response)
        assert server.active() == 1
        time.sleep(0.5)
        server.generator.gate.release()
        wait_until(lambda: server.active() == 0)
        assert server.generator.closed.is_set()
        assert server.resume(0).status_code == 404


def test_stop_ends_an_answer_at_once() -> None:
    with served() as server:
        with server.ask() as response:
            until_text(response)
            assert server.stop().status_code == 204
            server.generator.gate.release()
            wait_until(lambda: server.active() == 0, seconds=3)
        assert server.resume(0).status_code == 404


def test_a_question_stopped_before_it_began_does_not_outlive_its_connection() -> None:
    with served() as server:
        assert server.stop().status_code == 204
        with server.ask() as response:
            assert "X-Resume-Seconds" not in response.headers
            until_text(response)
        time.sleep(0.3)  # the server notices
        server.generator.gate.release()
        wait_until(lambda: server.active() == 0, seconds=3)


@pytest.mark.parametrize(("seconds", "number"), [(0, True), (30, False)])
def test_without_the_setting_or_the_id_an_answer_ends_with_its_connection(
    seconds: float, number: bool
) -> None:
    with served(answer_resume_seconds=seconds) as server:
        with server.ask(number=number) as response:
            assert "X-Resume-Seconds" not in response.headers
            lines = until_text(response)
        assert not any(line.startswith("id:") for line in lines)
        time.sleep(0.3)  # the server notices
        server.generator.gate.release()
        wait_until(lambda: server.active() == 0, seconds=3)
        assert server.resume(0).status_code == 404


def test_only_the_same_key_and_workspace_reach_an_answer(tmp_path: Path) -> None:
    admin = {"X-API-Key": "shared"}
    keys = str(keys_file(tmp_path))
    with served(admin, api_key="shared", api_keys_file=keys, workspaces_enabled=True) as server:
        assert (
            httpx.post(f"{server.url}/workspaces", json={"name": "legal"}, headers=admin)
        ).status_code < 300
        with server.ask(admin) as response:
            until_text(response)
        others = [{"X-API-Key": ALICE}, {"X-API-Key": BOB}, {**admin, "X-Workspace": "legal"}]
        for other in others:
            assert server.resume(0, other).status_code in (403, 404)
            server.stop(other)
        assert server.resume(0).status_code == 401
        server.generator.finish()
        assert events(server.resume(0, admin).text.splitlines())[-1][1]["type"] == "done"


# The parts a socket can't time: one event loop, a source made by hand.


def make_stream(
    source: AsyncGenerator[str], log: list[str], *, seconds: float = 30, keepalive: float = 15
) -> AnswerStream:
    return AnswerStream(
        "an-id",
        StreamOwner("key", ""),
        source,
        seconds=seconds,
        keepalive=": ping\n\n",
        keepalive_seconds=keepalive,
        on_stop=lambda: log.append("stopped"),
        on_close=lambda: log.append("closed"),
        on_over=lambda _: log.append("forgotten"),
    )


async def frames(count: int, size: int = 1) -> AsyncGenerator[str]:
    for index in range(count):
        await asyncio.sleep(0)
        yield f"data: {str(index) * size}\n\n"


def test_a_later_connection_takes_over_from_one_not_known_to_be_dead() -> None:
    async def run() -> None:
        go_on = asyncio.Event()

        async def source() -> AsyncGenerator[str]:
            yield "data: a\n\n"
            await go_on.wait()
            yield "data: b\n\n"

        stream = make_stream(source(), [])
        old = stream.read("old")
        assert [await anext(old), await anext(old)] == ["id: 0\n\n", "id: 1\ndata: a\n\n"]
        waiting = asyncio.ensure_future(anext(old, None))
        new = stream.read("new", 1)
        assert await anext(new) == "id: 1\n\n"
        assert await waiting is None  # the old one ends
        go_on.set()
        assert [frame async for frame in new] == ["id: 2\ndata: b\n\n"]
        stream.stop()

    asyncio.run(run())


def test_an_answer_finished_unseen_is_kept_longer(monkeypatch: pytest.MonkeyPatch) -> None:
    async def run() -> None:
        log: list[str] = []
        stream = make_stream(frames(3), log, seconds=0.05)
        reader = stream.read("one")
        await anext(reader)
        await reader.aclose()
        await asyncio.sleep(0.15)
        assert stream.ended and "forgotten" not in log
        assert len([frame async for frame in stream.read("two")]) == 4
        stream.stop()

    asyncio.run(run())


def test_a_quiet_answer_says_it_is_alive() -> None:
    async def run() -> None:
        async def source() -> AsyncGenerator[str]:
            await asyncio.sleep(5)
            yield ""

        stream = make_stream(source(), [], keepalive=0.01)
        reader = stream.read("one")
        assert [await anext(reader), await anext(reader)] == ["id: 0\n\n", ": ping\n\n"]
        stream.stop()
        await stream.closed()

    asyncio.run(run())


def test_stopped_before_its_first_step_it_still_gives_its_place_back() -> None:
    async def run() -> None:
        log: list[str] = []
        stream = make_stream(frames(3), log)
        reader = stream.read("one")
        await anext(reader)  # the task exists, and has not run
        stream.stop()
        await stream.closed()
        await asyncio.sleep(0)
        assert log[:2] == ["forgotten", "stopped"] and "closed" in log
        await reader.aclose()

        unread: list[str] = []
        never = make_stream(frames(3), unread)
        await never.stop_if_never_read()
        assert unread == ["forgotten", "stopped", "closed"]

    asyncio.run(run())


def test_an_answer_too_long_to_keep_still_reaches_its_reader(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(module, "MAX_STREAM_BYTES", 100)

    async def run() -> None:
        stream = make_stream(frames(9, size=50), [])
        got = [frame async for frame in stream.read("one")]
        assert len(got) == 10 and stream.full
        assert not stream.holds(3)
        stream.stop()

    asyncio.run(run())


def test_the_registry_forgets_old_answers(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(module, "MAX_FINISHED_STREAMS", 2)
    monkeypatch.setattr(module, "MAX_STOPPED_IDS", 2)
    owner = StreamOwner("key", "")
    registry = AnswerStreams()

    def stream(name: str) -> AnswerStream:
        made = make_stream(frames(1), [])
        made.id = name
        return made

    for name in "abcd":
        made = stream(name)
        made.ended = True
        assert registry.add(made)
    assert [name for name in "abcd" if registry.get(name, owner)] == ["c", "d"]
    assert not registry.add(stream("d"))
    for name in "xyz":
        assert not registry.stop(name, owner)
    assert registry.add(stream("x"))  # too long ago: its mark is gone
    assert not registry.add(stream("z"))
