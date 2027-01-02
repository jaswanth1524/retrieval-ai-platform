"""POST /admin/consistency/repair deletes nothing while a background import or a rebuild may
still give an original its document."""

from __future__ import annotations

import threading
from collections.abc import Iterator
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from api import consistency, imports
from api.dependencies import clear_dependency_caches
from api.raw_documents import RawDocumentStore
from tests.routes_http.support import upload_and_wait, wait_until
from tests.test_import_feed import Server


@pytest.fixture
def server(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[Server]:
    clear_dependency_caches()
    yield Server(tmp_path, monkeypatch, workspaces_enabled=True)
    monkeypatch.undo()
    clear_dependency_caches()


def _with_leftovers(client: TestClient, server: Server) -> RawDocumentStore:
    for n in range(6):
        upload_and_wait(client, f"{n}.txt", f"Intro\nnumber {n}".encode())
    store = RawDocumentStore(str(server.raw), 2)
    store.save("orphan.txt", b"left over")
    store.save("gone.txt", b"one")
    store.save("gone.txt", b"two")
    store.remove_current("gone.txt")
    return store


def _repair(client: TestClient, **remedies: bool) -> tuple[int, dict[str, object]]:
    answer = client.post("/admin/consistency/repair", json=remedies)
    return answer.status_code, answer.json()


@pytest.mark.parametrize("remedy", ["delete_orphan_originals", "delete_orphan_versions"])
def test_nothing_is_deleted_while_an_import_runs(server: Server, remedy: str) -> None:
    with server.start() as client:
        store = _with_leftovers(client, server)
        release = threading.Event()
        elsewhere = imports.start("archive", "x.zip", "legal", "other", lambda s: None)
        wait_until(lambda: elsewhere.finished_at)
        collection = str(server.settings.qdrant_collection)
        running = imports.start("archive", "a.zip", "", collection, lambda s: release.wait(20))
        code, body = _repair(client, **{remedy: True})
        assert code == 409 and "import" in str(body["detail"])
        # What deletes nothing still works.
        assert _repair(client, reindex_incomplete=True)[0] == 200
        release.set()
        wait_until(lambda: running.finished_at)
        assert store.size("orphan.txt") is not None
        assert _repair(client, **{remedy: True})[0] == 200


def test_nothing_is_deleted_while_a_rebuild_is_unfinished(server: Server) -> None:
    with server.start() as client:
        store = _with_leftovers(client, server)
        store.save("empty.txt", b"")  # can't be indexed, whatever happens
        store.begin_rebuild()  # stopped half way, by an error or a kill
        code, body = _repair(client, delete_orphan_originals=True)
        assert code == 409 and "docrag rebuild" in str(body["detail"])

        started = client.post("/admin/rebuild").json()
        path = f"/documents/imports/{started['import_id']}"
        wait_until(lambda: client.get(path).json()["finished_at"])
        assert client.get(path).json()["failed"] == 1
        # Through: the file that can't be indexed doesn't hold repair up for ever.
        code, body = _repair(client, delete_orphan_originals=True)
        assert (code, body["originals_deleted"]) == (200, ["empty.txt"])


def test_an_import_that_starts_meanwhile_stops_the_deletions(
    server: Server, monkeypatch: pytest.MonkeyPatch
) -> None:
    with server.start() as client:
        store = _with_leftovers(client, server)
        store.save("another.txt", b"left over too")
        answers = iter([None, None, "an import is running"])
        monkeypatch.setattr(consistency, "deletions_blocked", lambda *a: next(answers))
        code, body = _repair(client, delete_orphan_originals=True)
        assert code == 200
        assert body["originals_deleted"] == ["another.txt"] and body["left"] == ["orphan.txt"]
        assert store.size("orphan.txt") is not None


def test_a_server_bundle_or_a_sitemap_holds_repair_too(
    server: Server, monkeypatch: pytest.MonkeyPatch
) -> None:
    settings = server.settings
    store = RawDocumentStore(str(server.raw))
    assert consistency.deletions_blocked(settings, store) is None
    with monkeypatch.context() as patched:
        patched.setattr("api.imports.migrating", lambda: True)
        assert consistency.deletions_blocked(settings, store)
    with monkeypatch.context() as patched:
        patched.setattr("api.sitemap.importing_into", lambda collection: True)
        assert consistency.deletions_blocked(settings, store)
