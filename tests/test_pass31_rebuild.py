"""Pass 31: rebuild's skip, cancel and queue-refusal paths (api/rebuild.py)."""

from __future__ import annotations

import threading
from typing import Any

from fastapi import HTTPException

from api.ingestion import IngestionError
from api.rebuild import _tags, rebuild
from tests.factories import make_test_settings
from tests.helpers.rebuild import IndexedNames, StoredOriginals, rebuild_status


class _Backlog:
    def __init__(self, room: bool = True) -> None:
        self.room = room

    def has_spare_room(self, size: int) -> bool:
        return self.room


class _Queue:
    def __init__(self, refusals: dict[str, HTTPException] | None = None) -> None:
        self.backlog = _Backlog()
        self.refusals = refusals or {}
        self.queued: list[dict[str, Any]] = []

    def enqueue(self, **kwargs: Any) -> None:
        refusal = self.refusals.get(kwargs["filename"])
        if refusal is not None:
            raise refusal
        self.queued.append(kwargs)


def test_tags_from_details_are_normalised_and_bad_ones_dropped() -> None:
    assert _tags({"tags": [" Finance ", 3]}) == ("Finance",)
    assert _tags({"tags": "finance"}) == ()
    assert _tags({}) is None  # none recorded: the front matter's apply
    # Too many to be a document's tags: none rather than a failed rebuild.
    assert _tags({"tags": [f"t{n}" for n in range(500)]}) == ()


def test_rebuild_skips_originals_gone_since_the_list_was_read() -> None:
    store = StoredOriginals({"a.md": b"A", "c.md": None}, {"a.md": 1, "b.md": None, "c.md": 1})
    queue, status = _Queue(), rebuild_status()
    rebuild(["a.md", "b.md", "c.md"], IndexedNames(), make_test_settings(), store, queue, status)  # type: ignore[arg-type]
    assert [item["filename"] for item in queue.queued] == ["a.md"]
    assert queue.queued[0]["tags"] == ("Finance",)
    assert queue.queued[0]["kind"] == "rebuild"
    assert (status.queued, status.skipped, status.failed) == (1, 2, 0)


def test_a_document_indexed_meanwhile_is_refused_by_the_precondition() -> None:
    store = StoredOriginals({"a.md": b"A"}, {"a.md": 1})
    queue, repository = _Queue(), IndexedNames()
    rebuild(["a.md"], repository, make_test_settings(), store, queue, rebuild_status())  # type: ignore[arg-type]
    precondition = queue.queued[0]["precondition"]
    precondition()  # still absent: fine
    repository.indexed.add("a.md")
    try:
        precondition()
    except IngestionError as exc:
        assert "indexed while the rebuild ran" in str(exc)
    else:
        raise AssertionError("expected the precondition to refuse")


def test_a_full_queue_is_noted_and_the_rest_go_on_but_another_refusal_stops_it() -> None:
    store = StoredOriginals(
        {n: b"x" for n in ("a.md", "b.md", "c.md")}, dict.fromkeys(("a.md", "b.md", "c.md"), 1)
    )
    queue = _Queue({"a.md": HTTPException(503, "Queue full.")})
    status = rebuild_status()
    rebuild(["a.md", "b.md"], IndexedNames(), make_test_settings(), store, queue, status)  # type: ignore[arg-type]
    assert (status.queued, status.failed) == (1, 1)
    assert status.problems == ["a.md: Queue full."]

    queue = _Queue({"a.md": HTTPException(409, "Workspace is being deleted.")})
    status = rebuild_status()
    rebuild(["a.md", "b.md"], IndexedNames(), make_test_settings(), store, queue, status)  # type: ignore[arg-type]
    assert (status.queued, status.failed) == (0, 1)


def test_a_cancel_stops_before_the_next_original_and_while_waiting_for_room() -> None:
    store = StoredOriginals({"a.md": b"x"}, {"a.md": 1})
    status = rebuild_status()
    status.cancel.set()
    queue = _Queue()
    rebuild(["a.md"], IndexedNames(), make_test_settings(), store, queue, status)  # type: ignore[arg-type]
    assert queue.queued == []

    # No room, then cancelled while it waits.
    queue = _Queue()
    queue.backlog.room = False
    status = rebuild_status()
    threading.Timer(0.05, status.cancel.set).start()
    import api.imports as imports

    original = imports.ROOM_WAIT_SECONDS
    imports.ROOM_WAIT_SECONDS = 0.01
    try:
        rebuild(["a.md"], IndexedNames(), make_test_settings(), store, queue, status)  # type: ignore[arg-type]
    finally:
        imports.ROOM_WAIT_SECONDS = original
    assert queue.queued == []
