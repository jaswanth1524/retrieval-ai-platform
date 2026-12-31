"""A register's updates: which documents are read, how often, and what is kept when the
model, a document or the server goes away."""

from __future__ import annotations

import threading
import time
from collections.abc import Callable, Sequence
from pathlib import Path
from typing import Any

import pytest
from litellm.exceptions import APIConnectionError, BadRequestError, Timeout
from qdrant_client import QdrantClient

import api.main
from api.dependencies import clear_dependency_caches, get_register_store
from api.embeddings import EmbeddingError
from api.extraction import ExtractedValue, ExtractionField, ExtractionRow
from api.generation import GenerationError
from api.register_updates import RegisterUpdates, RegisterWorkspace, is_outage
from api.registers import MAX_FAILURES, Register, RegisterStore, rows_now
from api.repository import DocumentMetadata
from api.startup import loops, targets
from tests.factories import make_test_settings
from tests.routes_http.support import (
    FakeEmbeddingProvider,
    FakeGenerator,
    FakeReranker,
    hermetic_app,
    make_settings,
    upload_and_wait,
)

FIELDS = [ExtractionField("rent"), ExtractionField("start")]


def _failure(cause: BaseException) -> GenerationError:
    try:
        raise GenerationError("Generation provider request failed.") from cause
    except GenerationError as exc:
        return exc


DOWN = _failure(APIConnectionError("refused", "ollama", "llama3.1:8b"))
REFUSED = _failure(BadRequestError("too long", "llama3.1:8b", "ollama"))


class World:
    """A workspace's documents, and a model that reads them."""

    def __init__(self, tmp_path: Path, per_pass: int = 10) -> None:
        self.now = 1_000_000.0
        self.path = str(tmp_path / "registers.db")
        self.store = RegisterStore(self.path, clock=lambda: self.now)
        self.documents: dict[str, str] = {}
        self.tags: dict[str, tuple[str, ...]] = {}
        self.incomplete: set[str] = set()
        self.fails: dict[str, Exception] = {}
        self.unread_fields: set[str] = set()
        self.meanwhile: Callable[[str], None] = lambda name: None
        self.read: list[str] = []
        self.slots = 1
        self.gone = False
        self.per_pass = per_pass
        self.loop = self.restarted()

    def restarted(self) -> RegisterUpdates:
        return RegisterUpdates(
            self.store,
            lambda name: None if self.gone else RegisterWorkspace(self.listing, self.read_one),
            self.take_slot,
            per_pass=self.per_pass,
            yield_seconds=0,
        )

    def listing(self) -> dict[str, DocumentMetadata]:
        return {
            name: DocumentMetadata(
                chunk_count=1,
                page_count=1,
                byte_size=1,
                uploaded_at=1.0,
                tags=self.tags.get(name, ()),
                content_sha256=text,
                incomplete=name in self.incomplete,
            )
            for name, text in self.documents.items()
        }

    def take_slot(self) -> Any:
        if not self.slots:
            return None
        self.slots -= 1

        def release() -> None:
            self.slots += 1

        return release

    def read_one(
        self, name: str, fields: Sequence[ExtractionField], should_stop: Callable[[], bool]
    ) -> ExtractionRow:
        assert self.slots == 0, "read without a slot"
        self.read.append(name)
        text = self.documents.get(name)
        if text is None:
            return ExtractionRow(name, error="No indexed document by that name.")
        self.meanwhile(name)
        if name in self.fails:
            raise self.fails[name]
        unread = name in self.unread_fields
        return ExtractionRow(
            name,
            [
                ExtractedValue("rent", "found", text),
                ExtractedValue("start", "not_read" if unread else "not_found"),
            ],
            incomplete="not read: start (it failed)" if unread else None,
            content=text,
        )

    def add(self, **given: Any) -> Register:
        return self.store.add(
            **({"workspace": "", "name": "R", "fields": FIELDS, "created_by": "x"} | given)
        )

    def run(self, minutes: float = 0) -> list[str]:
        """A pass, ``minutes`` later: what it read."""

        self.now += minutes * 60
        self.read.clear()
        self.loop.run_once()
        return list(self.read)

    def states(self, register: Register) -> dict[str, str]:
        rows = rows_now(register, self.store.rows(register.id), self.listing())
        return {row.filename: row.state for row in rows}

    def rent(self, register: Register, name: str) -> str:
        value: str = self.store.rows(register.id)[name].values[0]["value"]
        return value


@pytest.fixture
def world(tmp_path: Path) -> World:
    return World(tmp_path)


def test_a_document_is_read_once_for_what_it_holds(world: World) -> None:
    register = world.add()
    world.documents = {"a.md": "900", "b.md": "950"}
    assert world.run() == ["a.md", "b.md"]
    assert world.run(1) == []
    # Nor after a restart, nor for a new tag.
    world.store = RegisterStore(world.path, clock=lambda: world.now)
    world.loop = world.restarted()
    world.tags["a.md"] = ("lease",)
    assert world.run(1) == []

    world.documents["a.md"] = "1,000"
    assert world.states(register) == {"a.md": "changed", "b.md": "read"}
    assert world.run(1) == ["a.md"]
    assert world.rent(register, "a.md") == "1,000"
    # One being written waits until it is whole.
    world.documents["c.md"] = "1"
    world.incomplete.add("c.md")
    assert world.run(1) == [] and world.states(register)["c.md"] == "waiting"
    world.incomplete.clear()
    assert world.run(1) == ["c.md"]


def test_only_what_the_register_covers(world: World) -> None:
    world.documents = {"a.md": "1", "b.md": "2", "c.md": "3"}
    world.tags = {"c.md": ("lease", "old")}
    world.add(filenames=["a.md", "gone.md"])
    world.add(tags=["lease"])
    assert sorted(world.run()) == ["a.md", "c.md"]
    # What an extraction read already isn't read again.
    row = ExtractionRow("b.md", [ExtractedValue("rent", "found", "2")], content="2")
    unread = ExtractionRow("a.md", error="The model is down.")
    world.add(filenames=["a.md", "b.md"], rows=[row, unread])
    assert world.run(1) == ["a.md"]


def test_so_many_in_a_pass_and_every_register_gets_its_turn(tmp_path: Path) -> None:
    world = World(tmp_path, per_pass=4)
    world.documents = {f"{number:02}.md": str(number) for number in range(20)}
    world.tags = {"19.md": ("small",)}
    big, small = world.add(), world.add(tags=["small"])
    assert len(world.run()) == 4
    assert world.states(small) == {"19.md": "read"}
    passes = [len(world.run(1)) for _ in range(6)]
    assert passes == [4, 4, 4, 4, 1, 0]
    assert set(world.states(big).values()) == {"read"}


def test_a_document_that_fails_is_tried_a_few_times_and_holds_nobody_up(world: World) -> None:
    register = world.add()
    world.documents = {"a.md": "1", "b.md": "2"}
    world.fails["a.md"] = REFUSED
    assert world.run() == ["a.md", "b.md"]
    assert world.states(register) == {"a.md": "failed", "b.md": "read"}
    assert world.store.rows(register.id)["a.md"].error == str(REFUSED)
    assert world.run(1) == []
    tries = 1
    for _ in range(200):
        tries += len(world.run(60))
    assert tries == MAX_FAILURES
    # Another version of it is another matter, and so is being asked for.
    world.documents["a.md"] = "1b"
    assert world.run(1) == ["a.md"]
    assert world.store.retry_failed(register.id) == 1
    del world.fails["a.md"]
    assert world.run(1) == ["a.md"]
    assert world.states(register) == {"a.md": "read", "b.md": "read"}
    assert world.store.rows(register.id)["a.md"].error is None


def test_a_changed_document_that_fails_keeps_its_earlier_values(world: World) -> None:
    register = world.add()
    world.documents = {"a.md": "1"}
    world.run()
    world.documents["a.md"] = "2"
    world.fails["a.md"] = REFUSED
    world.run(1)
    assert world.states(register) == {"a.md": "failed"}
    assert world.rent(register, "a.md") == "1"


def test_while_the_model_is_down_no_try_counts_and_the_passes_wait(world: World) -> None:
    register = world.add()
    world.documents = {f"{number}.md": str(number) for number in range(5)}
    world.fails = dict.fromkeys(world.documents, DOWN)
    asked = [len(world.run(1)) for _ in range(24 * 60)]
    # A day of it: a try at a time, soon no more than one an hour.
    assert max(asked) == 1 and sum(asked) < 35
    assert set(world.states(register).values()) == {"waiting"}
    assert "Generation provider" in str(world.store.rows(register.id)["0.md"].error)
    world.fails.clear()
    assert world.run(60) and set(world.states(register).values()) == {"read"}
    world.documents["0.md"] = "new"
    assert world.run(1) == ["0.md"]


def test_the_pause_ends_when_someone_asks(world: World) -> None:
    register = world.add()
    world.documents = {"a.md": "1"}
    world.fails["a.md"] = DOWN
    world.run()
    world.fails.clear()
    assert world.run(0.5) == []
    world.loop.resume()
    assert world.run() == ["a.md"]
    assert world.states(register) == {"a.md": "read"}


def test_fields_left_unread_are_tried_again_and_the_read_ones_kept(world: World) -> None:
    register = world.add()
    world.documents = {"a.md": "1"}
    world.unread_fields = {"a.md"}
    tries = sum(len(world.run(60)) for _ in range(100))
    assert tries == MAX_FAILURES and world.states(register) == {"a.md": "read"}
    world.fails["a.md"] = REFUSED
    world.store.retry_failed(register.id)
    world.run(1)
    assert world.rent(register, "a.md") == "1"
    world.fails.clear()
    world.unread_fields.clear()
    world.store.retry_failed(register.id)
    world.run(60)
    row = world.store.rows(register.id)["a.md"]
    assert row.incomplete is None and [v["status"] for v in row.values] == ["found", "not_found"]
    assert world.run(6000) == []


def test_a_document_or_register_deleted_while_it_is_read_leaves_no_row(world: World) -> None:
    register = world.add()
    world.documents = {"a.md": "1"}

    def deleted(name: str) -> None:
        del world.documents[name]
        world.store.forget_document("", name)

    world.meanwhile = deleted
    assert world.run() == ["a.md"]
    assert world.store.rows(register.id) == {}

    world.documents = {"a.md": "1"}
    world.meanwhile = lambda name: world.store.delete(register.id)
    assert world.run(1) == ["a.md"]
    assert world.store.rows(register.id) == {}
    assert world.run(1) == []


def test_a_document_replaced_while_it_is_read_is_read_again(world: World) -> None:
    register = world.add()
    world.documents = {"a.md": "1"}
    world.meanwhile = lambda name: world.documents.update({name: "2"})
    world.run()
    # Read as "1", but listed as "2" since.
    assert world.states(register) == {"a.md": "changed"}
    assert world.run(1) == ["a.md"] and world.states(register) == {"a.md": "read"}


def test_a_document_that_never_reads_as_it_is_listed_is_not_read_for_ever(world: World) -> None:
    world.add()
    world.documents = {"a.md": "1"}
    real = world.read_one

    def otherwise(name: str, *given: Any) -> ExtractionRow:
        row = real(name, *given)
        row.content = ""
        return row

    world.read_one = otherwise  # type: ignore[method-assign]
    world.loop = world.restarted()
    assert sum(len(world.run(600)) for _ in range(100)) == MAX_FAILURES


def test_an_index_that_lists_nothing_for_a_while_loses_no_row(world: World) -> None:
    register = world.add()
    world.documents = {"a.md": "1"}
    world.run()
    kept, world.documents = world.documents, {}
    assert world.run(1) == [] and world.states(register) == {}
    world.gone = True
    assert world.run(1) == []
    world.gone, world.documents = False, kept
    assert world.run(1) == [] and world.states(register) == {"a.md": "read"}


def test_it_waits_for_a_slot_and_stops_when_told(world: World) -> None:
    world.add()
    world.documents = {"a.md": "1", "b.md": "2"}
    world.slots = 0
    running = threading.Thread(target=world.loop.run_once)
    running.start()
    time.sleep(0.1)
    assert world.read == []
    world.loop.request_stop()
    running.join(timeout=3)
    assert not running.is_alive() and world.read == []

    # A call cut off by the server closing is no failure of the document's.
    world.slots = 1
    world.loop = world.restarted()
    world.meanwhile = lambda name: world.loop.request_stop()
    world.fails["a.md"] = RuntimeError("client closed")
    assert world.run(1) == ["a.md"]
    assert world.store.rows(world.store.all()[0].id) == {}


@pytest.mark.parametrize(
    ("exc", "outage"),
    [
        (DOWN, True),
        (REFUSED, False),
        (_failure(Timeout("slow", "m", "p")), False),
        (GenerationError("waited too long for the model"), True),
        (EmbeddingError("no model"), True),
        (ValueError("a bug"), False),
    ],
)
def test_what_is_an_outage(exc: Exception, outage: bool) -> None:
    assert is_outage(exc) is outage


def test_the_running_server_reads_new_documents(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The real loop, reader and pipeline over an in-memory index."""

    from fastapi.testclient import TestClient

    clear_dependency_caches()
    settings = make_settings(
        register_store_path=str(tmp_path / "r.db"), extraction_enabled=True, workspaces_enabled=True
    )
    qdrant = QdrantClient(":memory:")
    monkeypatch.setattr(api.main, "get_app_settings", lambda: settings)
    monkeypatch.setattr(loops, "get_qdrant_client", lambda: qdrant)
    monkeypatch.setattr(targets, "get_qdrant_client", lambda: qdrant)
    monkeypatch.setattr(loops, "get_embedding_provider", FakeEmbeddingProvider)
    monkeypatch.setattr(targets, "get_embedding_provider", FakeEmbeddingProvider)
    monkeypatch.setattr(loops, "get_reranker", FakeReranker)
    monkeypatch.setattr(
        loops, "get_generator", lambda: FakeGenerator("rent: 900 EUR [1]\nstart: NOT FOUND")
    )
    store = get_register_store(settings)
    assert store is not None
    with TestClient(hermetic_app(settings, qdrant)) as client:
        client.post("/workspaces", json={"name": "legal"})
        for workspace in ("", "legal"):
            headers = {"X-Workspace": workspace}
            upload_and_wait(client, "a.md", b"# T\nThe rent is 900 EUR.", headers=headers)
            made = store.add(workspace=workspace, name="R", fields=FIELDS, created_by="x")
            path = f"/registers/{made.id}"
            assert client.post(f"{path}/run", headers=headers).status_code == 202
            for _ in range(100):
                page = client.get(path, headers=headers).json()
                if page["rows"][0]["state"] == "read":
                    break
                time.sleep(0.05)
            (row,) = page["rows"]
            assert row["values"][0]["value"] == "900 EUR" and row["values"][0]["sources"]
            assert page["register_info"]["updating"] is True
    clear_dependency_caches()


def test_no_loop_without_registers_or_extraction(tmp_path: Path) -> None:
    path = str(tmp_path / "r.db")
    assert loops.start_register_updates(make_test_settings(extraction_enabled=True)) is None
    off = make_test_settings(register_store_path=path, extraction_enabled=False)
    assert loops.start_register_updates(off) is None
    clear_dependency_caches()
