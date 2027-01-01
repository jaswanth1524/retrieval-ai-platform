"""Rebuilding the index from the stored originals (api/rebuild.py)."""

from __future__ import annotations

import threading
from collections.abc import Callable
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from fastapi import HTTPException
from fastapi.testclient import TestClient

from api.ingestion import IngestionError
from api.rebuild import _tags, rebuild
from tests.factories import make_test_settings
from tests.helpers.rebuild import IndexedNames, StoredOriginals, rebuild_status
from tests.helpers.servers import lose_the_index, server_and_qdrant
from tests.routes_http.support import upload_and_wait, wait_until


def _import_finished(client: TestClient, import_id: str) -> Callable[[], bool]:
    def finished() -> bool:
        status = client.get(f"/documents/imports/{import_id}").json()
        return status["finished_at"] is not None

    return finished


def test_a_lost_index_is_rebuilt_from_the_originals_with_their_tags_and_dates(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    raw = tmp_path / "raw"
    with server_and_qdrant(monkeypatch, raw_document_dir=str(raw)) as (client, qdrant):
        for index in range(3):
            upload_and_wait(client, f"d{index}.txt", f"Intro\ndocument {index}".encode())
        assert (
            client.patch("/documents/d1.txt/tags", json={"tags": ["hr", "2024"]}).status_code == 200
        )
        before = client.get("/documents").json()
        # An original kept by a release before details were: indexed as a plain upload.
        (raw / "old.txt").write_bytes(b"Intro\nan older original")

        lose_the_index(qdrant)
        assert len(client.get("/documents").json()["filenames"]) == 3  # cached
        # The check reads the index as it is now, not the cache.
        assert len(client.get("/admin/consistency").json()["originals_without_document"]) == 4

        started = client.post("/admin/rebuild")
        assert started.status_code == 202, started.text
        assert started.json()["originals"] == 4
        wait_until(_import_finished(client, started.json()["import_id"]))
        wait_until(lambda: len(client.get("/documents").json()["filenames"]) == 4)

        after = client.get("/documents").json()
        assert after["tags"] == {"d1.txt": ["hr", "2024"]}
        for name in ("d0.txt", "d1.txt", "d2.txt"):
            assert after["uploaded_ats"][name] == before["uploaded_ats"][name]
        status = client.get(f"/documents/imports/{started.json()['import_id']}").json()
        assert (status["kind"], status["state"], status["queued"]) == ("rebuild", "done", 4)
        # Nothing left to do: a second rebuild starts nothing.
        again = client.post("/admin/rebuild").json()
        assert again == {"import_id": None, "originals": 0}


def test_a_rebuild_needs_stored_originals(monkeypatch: pytest.MonkeyPatch) -> None:
    with server_and_qdrant(monkeypatch) as (client, _):
        refused = client.post("/admin/rebuild")
        assert refused.status_code == 409 and "RAW_DOCUMENT_DIR" in refused.json()["detail"]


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


def test_a_document_indexed_during_a_rebuild_is_a_refusal_not_a_failure(tmp_path: Path) -> None:
    from api.ingestion import IngestRefusedError
    from api.routes.backup import _still_absent

    repository = SimpleNamespace(content_identity=lambda settings, name: ("sha", 1))
    with pytest.raises(IngestRefusedError):
        _still_absent(repository, make_test_settings(), "a.pdf")  # type: ignore[arg-type]


class _RacingBacklog:
    def has_spare_room(self, size: int) -> bool:
        return True


class _RacingQueue:
    """Refuses the first ``refusals`` reservations as full (an upload took the room)."""

    def __init__(self, refusals: int) -> None:
        self.refusals = refusals
        self.backlog = _RacingBacklog()
        self.queued: list[str] = []

    def enqueue(self, **values: Any) -> None:
        if self.refusals:
            self.refusals -= 1
            raise HTTPException(503, "Queue full.")
        self.queued.append(values["filename"])


def test_a_rebuild_that_loses_the_race_for_room_waits_and_queues() -> None:
    from api.imports import ENQUEUE_ATTEMPTS
    from api.rebuild import rebuild
    from tests.helpers.rebuild import IndexedNames, StoredOriginals, rebuild_status

    store = StoredOriginals({"a.md": b"x"}, {"a.md": 1})
    queue = _RacingQueue(refusals=2)
    status = rebuild_status()
    rebuild(["a.md"], IndexedNames(), make_test_settings(), store, queue, status)  # type: ignore[arg-type]
    assert queue.queued == ["a.md"]
    assert (status.queued, status.failed) == (1, 0)
    # A queue that never makes room: given up on, and noted.
    queue = _RacingQueue(refusals=ENQUEUE_ATTEMPTS)
    status = rebuild_status()
    rebuild(["a.md"], IndexedNames(), make_test_settings(), store, queue, status)  # type: ignore[arg-type]
    assert (status.queued, status.failed) == (0, 1)


def test_a_rebuild_leaves_tags_open_when_none_were_recorded() -> None:
    assert _tags({"uploaded_at": 5.0}) is None  # the front matter's then apply
    assert _tags({"tags": []}) == ()
    assert _tags({"tags": ["hr"]}) == ("hr",)
