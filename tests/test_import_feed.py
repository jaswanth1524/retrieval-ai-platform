"""Background imports to their end (api/import_feed.py): the jobs are followed, an outage is
waited out, and a restart goes on where it stopped."""

from __future__ import annotations

import io
import json
import threading
import zipfile
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from qdrant_client import QdrantClient
from qdrant_client.http.exceptions import ResponseHandlingException

from api import import_feed, imports
from api.chunking import HeuristicTokenCounter
from api.dependencies import clear_dependency_caches
from api.raw_documents import RawDocumentStore
from api.repository import VectorRepository
from api.startup import recovery, targets
from tests.routes_http.support import (
    FakeEmbeddingProvider,
    hermetic_app,
    make_settings,
    upload_and_wait,
    wait_until,
)


class Server:
    """An app whose folders and Qdrant outlive it, so that it can be started again."""

    def __init__(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, **settings: Any) -> None:
        self.spool = tmp_path / "imports"
        self.raw = tmp_path / "raw"
        self.settings = make_settings(
            raw_document_dir=str(self.raw), import_spool_dir=str(self.spool), **settings
        )
        self.qdrant = QdrantClient(":memory:")
        self.down = False
        monkeypatch.setattr("api.main.get_app_settings", lambda: self.settings)
        monkeypatch.setattr("api.dependencies.get_app_settings", lambda: self.settings)
        monkeypatch.setattr(recovery, "get_qdrant_client", lambda: self.qdrant)
        monkeypatch.setattr(targets, "get_qdrant_client", lambda: self.qdrant)
        monkeypatch.setattr(recovery, "get_embedding_provider", lambda: FakeEmbeddingProvider())
        monkeypatch.setattr(targets, "get_embedding_provider", lambda: FakeEmbeddingProvider())
        monkeypatch.setattr(recovery, "get_token_counter", lambda: HeuristicTokenCounter())
        monkeypatch.setattr(import_feed, "FIRST_WAIT_SECONDS", 0.01)
        monkeypatch.setattr(import_feed, "LONGEST_WAIT_SECONDS", 0.02)
        monkeypatch.setattr(imports, "ROOM_WAIT_SECONDS", 0.01)
        for name in ("upsert", "answers", "content_identity"):
            monkeypatch.setattr(VectorRepository, name, self._away(getattr(VectorRepository, name)))

    def _away(self, real: Callable[..., Any]) -> Callable[..., Any]:
        def call(repository: VectorRepository, *args: Any, **kwargs: Any) -> Any:
            if self.down and real.__name__ == "answers":
                return False
            if self.down:
                raise ResponseHandlingException(ConnectionError("refused"))
            return real(repository, *args, **kwargs)

        return call

    def start(self) -> TestClient:
        return TestClient(hermetic_app(self.settings, self.qdrant))

    def names(self, client: TestClient) -> list[str]:
        return sorted(client.get("/documents").json()["filenames"])


@pytest.fixture
def server(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[Server]:
    clear_dependency_caches()
    yield Server(tmp_path, monkeypatch)
    monkeypatch.undo()
    clear_dependency_caches()


def _zip(files: dict[str, bytes]) -> bytes:
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        for name, content in files.items():
            archive.writestr(name, content)
    return buffer.getvalue()


def _documents(count: int) -> dict[str, bytes]:
    return {f"{n:02}.txt": f"Intro\nnumber {n}".encode() for n in range(count)}


def _send(client: TestClient, files: dict[str, bytes]) -> str:
    sent = client.post(
        "/documents/archive",
        files={"file": ("corpus.zip", _zip(files))},
        data={"background": "true"},
    )
    assert sent.status_code == 202, sent.text
    return str(sent.json()["import_id"])


def _status(client: TestClient, import_id: str) -> dict[str, Any]:
    status: dict[str, Any] = client.get(f"/documents/imports/{import_id}").json()
    return status


def _ended(client: TestClient, import_id: str) -> dict[str, Any]:
    wait_until(lambda: _status(client, import_id)["finished_at"], timeout=20)
    return _status(client, import_id)


def test_an_import_ends_with_its_jobs_and_counts_them(server: Server) -> None:
    files = {**_documents(3), "empty.txt": b"", "photo.png": b"x"}
    with server.start() as client:
        status = _ended(client, _send(client, files))
        assert (status["queued"], status["indexed"], status["failed"], status["skipped"]) == (
            4,
            3,
            1,
            1,
        )
        assert any("empty.txt" in problem for problem in status["problems"])
        assert server.names(client) == ["00.txt", "01.txt", "02.txt"]  # already
        assert list(server.spool.iterdir()) == []


@pytest.mark.parametrize("backend", ["memory", "sqlite"])
def test_an_outage_is_waited_out_and_every_document_comes_in(
    server: Server, tmp_path: Path, backend: str
) -> None:
    server.settings = server.settings.model_copy(
        update={"job_store_backend": backend, "job_store_path": str(tmp_path / "jobs.db")}
    )
    with server.start() as client:
        upload_and_wait(client, "before.txt", b"Intro\nbefore")
        server.down = True
        import_id = _send(client, _documents(12))
        wait_until(lambda: any("waiting" in p for p in _status(client, import_id)["problems"]))
        during = _status(client, import_id)
        assert during["state"] == "running" and during["failed"] == 0
        assert list(server.spool.glob("*.zip"))  # still there for a restart
        server.down = False
        status = _ended(client, import_id)
        assert (status["queued"], status["indexed"], status["failed"]) == (12, 12, 0)
        assert status["problems"] == []  # over: nothing to report
        assert client.get("/documents/jobs", params={"state": "failed"}).json()["jobs"] == []
        assert len(server.names(client)) == 13


def test_waiting_ends_with_a_cancel_or_with_its_time(
    server: Server, monkeypatch: pytest.MonkeyPatch
) -> None:
    with server.start() as client:
        server.down = True
        import_id = _send(client, _documents(3))
        wait_until(lambda: _status(client, import_id)["problems"])
        client.delete(f"/documents/imports/{import_id}")
        status = _ended(client, import_id)
        assert status["state"] == "cancelled" and status["indexed"] == 0
        assert list(server.spool.iterdir()) == []  # asked for: nothing kept

        monkeypatch.setattr(import_feed, "OUTAGE_WAIT_SECONDS", 0.05)
        status = _ended(client, _send(client, _documents(3)))
        assert status["state"] == "failed"
        assert "next start" in status["problems"][-1]
        assert len(list(server.spool.glob("*.import.json"))) == 1  # kept, to go on
    server.down = False
    with server.start() as client:
        wait_until(lambda: len(server.names(client)) == 3, timeout=20)


def test_a_document_that_keeps_failing_does_not_hold_the_others_back(
    server: Server, monkeypatch: pytest.MonkeyPatch
) -> None:
    from api.embeddings import EmbeddingError

    real = FakeEmbeddingProvider.embed_texts

    def poisoned(self: FakeEmbeddingProvider, texts: Any) -> Any:
        if any("number 1" in text for text in texts):
            raise EmbeddingError("this text can't be embedded")
        return real(self, texts)

    monkeypatch.setattr(FakeEmbeddingProvider, "embed_texts", poisoned)
    with server.start() as client:
        status = _ended(client, _send(client, _documents(4)))
        assert (status["indexed"], status["failed"]) == (3, 1)
        assert "01.txt" in status["problems"][0]


def _cut_off(server: Server, client: TestClient, files: dict[str, bytes], after: int) -> None:
    """The import of ``files`` stopped as a kill would: ``after`` documents in, the zip,
    its record and its progress left behind."""

    kept: dict[str, bytes] = {}
    held = threading.Event()
    real = import_feed.ImportFeed.send

    def send(self: import_feed.ImportFeed, name: str, *args: Any, **kwargs: Any) -> Any:
        if self.status.queued >= after:
            wait_until(lambda: self._settle() and self.status.indexed >= after)  # noqa: SLF001
            kept.update({p.name: p.read_bytes() for p in server.spool.iterdir()})
            held.set()
            self.status.cancel.set()
            return None
        return real(self, name, *args, **kwargs)

    with pytest.MonkeyPatch.context() as patched:
        patched.setattr(import_feed.ImportFeed, "send", send)
        import_id = _send(client, files)
        assert held.wait(20)
        _ended(client, import_id)
    assert len(kept) == 3
    for name, content in kept.items():
        (server.spool / name).write_bytes(content)


def test_a_resumed_zip_leaves_what_changed_since_alone(server: Server) -> None:
    files = {f"{n}.txt": f"Intro\nfrom the zip {n}".encode() for n in range(6)}
    with server.start() as client:
        for name in ("3.txt", "4.txt"):
            upload_and_wait(client, name, b"Intro\nthe old one")
        _cut_off(server, client, files, after=2)
        assert client.delete("/documents/0.txt").status_code == 200  # imported, then deleted
        assert client.delete("/documents/3.txt").status_code == 200  # not reached yet
        upload_and_wait(client, "5.txt", b"Intro\nuploaded since")

        (resumed,) = recovery.resume_imports(server.settings)
        status = _ended(client, resumed)
        assert server.names(client) == ["1.txt", "2.txt", "4.txt", "5.txt"]

        def text(name: str) -> str:
            chunks = client.get(f"/documents/{name}/content").json()["chunks"]
            return " ".join(chunk["text"] for chunk in chunks)

        assert "since" in text("5.txt")
        assert "from the zip" in text("2.txt") and "from the zip" in text("4.txt")
        assert (status["queued"], status["indexed"], status["skipped"], status["failed"]) == (
            6,
            4,
            2,
            0,
        )
        assert list(server.spool.iterdir()) == []


def test_a_torn_or_missing_progress_file_only_loses_what_it_said(tmp_path: Path) -> None:
    record = tmp_path / "docrag-import-1.zip.import.json"
    record.write_text("{}")
    progress = imports.ImportProgress.beside(record)
    progress.begin("", {"a.txt": None, "b.txt": "abc"})
    progress.ended("", "a.txt", "failed", "a.txt: empty")
    with open(progress.path, "a", encoding="utf-8") as handle:  # type: ignore[arg-type]
        handle.write('\n["end", "", "b.tx')  # killed while writing it
    again = imports.ImportProgress.beside(record)
    assert again.began("") == {"a.txt": None, "b.txt": "abc"}
    assert again.results("") == {"a.txt": ("failed", "a.txt: empty")}
    again.ended("", "b.txt", "indexed")  # on a line of its own, after the torn one
    assert imports.ImportProgress.beside(record).results("")["b.txt"] == ("indexed", None)
    record.unlink()
    assert imports.leftover(tmp_path) == [] and list(tmp_path.iterdir()) == []


def test_a_rebuild_cut_off_by_a_restart_goes_on_at_the_next_start(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    clear_dependency_caches()
    server = Server(tmp_path, monkeypatch)
    # Without IMPORT_SPOOL_DIR too: what it needs is with the originals.
    server.settings = server.settings.model_copy(update={"import_spool_dir": ""})
    try:
        store = RawDocumentStore(str(server.raw))
        for name, content in _documents(4).items():
            store.save(name, content)
        store.save("empty.txt", b"")
        store.begin_rebuild()
        with server.start() as client:
            wait_until(lambda: len(server.names(client)) == 4, timeout=20)
            (listed,) = client.get("/documents/imports").json()["imports"]
            assert listed["kind"] == "rebuild" and listed["resumed"] is True
            status = _ended(client, listed["id"])
            assert (status["indexed"], status["failed"]) == (4, 1)
            # Every job ended, the bad file's too: it isn't tried at every start.
            assert not store.rebuild_unfinished()
            assert "empty.txt" in store.stored_names() and len(store.stored_names()) == 5
    finally:
        monkeypatch.undo()
        clear_dependency_caches()


def test_a_rebuild_interrupted_by_the_shutdown_stays_unfinished_and_a_cancelled_one_does_not(
    server: Server,
) -> None:
    store = RawDocumentStore(str(server.raw))
    for name, content in _documents(3).items():
        store.save(name, content)
    with server.start() as client:
        server.down = True
        client.post("/admin/rebuild").json()
        wait_until(lambda: client.get("/documents/imports").json()["imports"][0]["problems"])
        assert store.rebuild_unfinished()
    assert store.rebuild_unfinished()
    with server.start() as client:  # resumed, and Qdrant still away
        newest = lambda: client.get("/documents/imports").json()["imports"][0]  # noqa: E731
        wait_until(lambda: newest()["resumed"])
        listed = newest()
        client.delete(f"/documents/imports/{listed['id']}")
        _ended(client, listed["id"])
        assert not store.rebuild_unfinished()
        server.down = False


def test_a_server_bundle_is_resumed(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from tests.helpers.servers import packed_server

    bundle = packed_server(tmp_path, monkeypatch)
    clear_dependency_caches()
    server = Server(tmp_path, monkeypatch, workspaces_enabled=True)
    try:
        with server.start():
            server.down = True
        # The bundle as a killed server leaves it: spooled, its record beside it.
        server.spool.mkdir(exist_ok=True)
        spool = imports.spool_upload(io.BytesIO(bundle), "docrag-migrate-", server.spool)
        imports.remember(
            server.spool, {"kind": "migrate", "name": "server.zip", "workspace": ""}, spool
        )
        server.down = False
        with server.start() as client:
            wait_until(lambda: client.get("/documents/imports").json()["imports"], timeout=20)
            (listed,) = client.get("/documents/imports").json()["imports"]
            status = _ended(client, listed["id"])
            assert status["kind"] == "migrate" and status["resumed"] is True
            assert (status["indexed"], status["failed"]) == (2, 0)
            legal = client.get("/documents", headers={"X-Workspace": "legal"}).json()
            assert legal["filenames"] == ["contract.txt"]
            assert list(server.spool.iterdir()) == []
    finally:
        monkeypatch.undo()
        clear_dependency_caches()


def test_leftovers_are_resumed_in_the_order_they_were_sent(tmp_path: Path) -> None:
    for sent, name in ((30.0, "third"), (10.0, "first"), (20.0, "second")):
        path = imports.remember(tmp_path, {"kind": "restore", "stored": name})
        path.write_text(json.dumps({**json.loads(path.read_text()), "sent": sent}))
    assert [record["stored"] for _, record, _ in imports.leftover(tmp_path)] == [
        "first",
        "second",
        "third",
    ]
