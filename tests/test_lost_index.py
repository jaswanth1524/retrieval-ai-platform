"""An index that was lost: told apart from an empty one, reported once, and never taken for the
truth."""

from __future__ import annotations

import threading
import time
from collections.abc import Sequence
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from qdrant_client import QdrantClient

from api.dependencies import clear_dependency_caches
from api.repository import VectorRepository
from api.startup import recovery, targets
from tests.factories import make_test_settings
from tests.routes_http.support import hermetic_app, make_settings, upload_and_wait
from tests.test_pipeline import StaticEmbeddingProvider, make_embedding
from tests.test_pipeline import make_settings as pipeline_settings


def test_repair_will_not_delete_the_originals_of_a_lost_index(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    clear_dependency_caches()
    raw = tmp_path / "raw"
    qdrant = QdrantClient(":memory:")
    settings = make_settings(raw_document_dir=str(raw))
    monkeypatch.setattr("api.main.get_app_settings", lambda: settings)
    monkeypatch.setattr("api.dependencies.get_app_settings", lambda: settings)
    app = hermetic_app(settings, qdrant)
    try:
        _lost_index_repair(app, qdrant, raw)
    finally:
        monkeypatch.undo()
        clear_dependency_caches()


def _lost_index_repair(app: object, qdrant: QdrantClient, raw: Path) -> None:
    with TestClient(app) as client:  # type: ignore[arg-type]
        for index in range(6):
            upload_and_wait(client, f"d{index}.txt", f"Intro\ndocument {index}".encode())
        # The index is lost; the originals are all that is left.
        for collection in qdrant.get_collections().collections:
            qdrant.delete_collection(collection.name)
        from api.repository import clear_metadata_cache

        clear_metadata_cache()
        report = client.get("/admin/consistency").json()
        assert len(report["originals_without_document"]) == 6
        refused = client.post("/admin/consistency/repair", json={"delete_orphan_originals": True})
        assert refused.status_code == 409 and "index looks lost" in refused.json()["detail"]
        assert len(list(raw.glob("d*.txt"))) == 6
        forced = client.post(
            "/admin/consistency/repair",
            json={"delete_orphan_originals": True, "delete_despite_lost_index": True},
        )
        assert forced.status_code == 200 and len(forced.json()["originals_deleted"]) == 6


def test_a_lost_index_is_reported_at_startup_and_rebuilt_when_asked(
    tmp_path: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    from api.chunking import HeuristicTokenCounter
    from api.raw_documents import RawDocumentStore

    client = QdrantClient(":memory:")
    monkeypatch.setattr(recovery, "get_qdrant_client", lambda: client)
    monkeypatch.setattr(targets, "get_qdrant_client", lambda: client)

    def no_model() -> Any:
        raise AssertionError("detecting a lost index must not load the tokenizer")

    monkeypatch.setattr(recovery, "get_token_counter", no_model)
    sent: list[tuple[str, str]] = []
    monkeypatch.setattr(recovery, "notify", lambda event, text: sent.append((event, text)))
    started: list[str] = []
    monkeypatch.setattr(recovery, "start_rebuild", lambda *a, **k: started.append("rebuild"))
    RawDocumentStore(str(tmp_path)).save("a.txt", b"Intro\nalpha")

    from api.dependencies import clear_dependency_caches

    settings = make_test_settings(raw_document_dir=str(tmp_path))
    clear_dependency_caches()
    monkeypatch.setattr("api.dependencies.get_app_settings", lambda: settings)
    assert recovery.check_for_lost_index(settings) == ["default"]
    assert sent and sent[0][0] == "index_lost" and "docrag rebuild" in sent[0][1]
    assert started == []

    sent.clear()
    monkeypatch.setattr(recovery, "get_token_counter", lambda: HeuristicTokenCounter())
    on = make_test_settings(raw_document_dir=str(tmp_path), auto_rebuild_lost_index=True)
    assert recovery.check_for_lost_index(on) == ["default"]
    assert started == ["rebuild"] and "being rebuilt" in sent[0][1]
    monkeypatch.undo()
    clear_dependency_caches()


class _Each(StaticEmbeddingProvider):
    def embed_texts(self, texts: Sequence[str]) -> list[Any]:
        return [make_embedding(1.0) for _ in texts]


def test_a_backup_after_the_index_is_lost_keeps_the_originals_and_the_last_full_backup(
    tmp_path: Any,
) -> None:
    import json
    import threading
    import time
    import zipfile

    from api.pipeline import IngestService
    from api.raw_documents import RawDocumentStore
    from api.scheduled_backup import ScheduledBackup, WorkspaceTarget, backups_in

    settings = pipeline_settings(
        raw_document_dir=str(tmp_path / "raw"),
        backup_dir=str(tmp_path / "backups"),
        backup_interval_hours=1,
        backup_keep=1,
    )
    client = QdrantClient(":memory:")
    repository = VectorRepository(client)
    store = RawDocumentStore(str(tmp_path / "raw"), 0)
    for name in ("a.txt", "b.txt"):
        IngestService(repository, _Each([]), settings).ingest(
            name, b"Intro\nalpha " + name.encode()
        )
        store.save(name, b"Intro\nalpha " + name.encode())
        store.save_details(name, {"tags": ["kept"], "uploaded_at": 5.0})
    clock = [time.time()]
    backup = ScheduledBackup(
        settings,
        repository,
        lambda: [WorkspaceTarget(settings, store)],
        None,
        threading.Lock(),
        clock=lambda: clock[0],
    )
    written = backup.run_once()
    assert written, backup.last
    first = written[0]

    # The index is lost (a wiped volume): the originals are still on disk.
    client.delete_collection(settings.qdrant_collection)
    repository.forget_listing(settings)
    clock[0] += 7200
    second = backup.run_once()[0]
    with zipfile.ZipFile(second) as archive:
        manifest = json.loads(archive.read("manifest.json"))
    entries = {doc["filename"]: doc for doc in manifest["documents"]}
    assert set(entries) == {"a.txt", "b.txt"}
    assert entries["a.txt"]["not_indexed"] is True and entries["a.txt"]["tags"] == ["kept"]
    assert backup.last is not None and backup.last.ok

    # The originals go too: a backup holding nothing is reported, and the last backup
    # that held documents outlives BACKUP_KEEP=1.
    for name in ("a.txt", "b.txt"):
        store.remove_current(name)
    clock[0] += 7200
    third = backup.run_once()[0]
    assert backup.last is not None and not backup.last.ok
    assert "holds 0 documents with their originals" in (backup.last.error or "")
    assert second in backups_in(tmp_path / "backups" / "default")
    assert third.exists() and not first.exists()


def test_an_index_with_no_document_left_is_a_lost_one_however_small_the_corpus() -> None:
    from api.consistency import ConsistencyReport, looks_like_a_lost_index

    lost = ConsistencyReport(
        documents=0, originals_kept=True, originals_without_document=["a", "b"]
    )
    assert looks_like_a_lost_index(lost, 2)
    leftovers = ConsistencyReport(
        documents=3, originals_kept=True, originals_without_document=["a", "b"]
    )
    assert not looks_like_a_lost_index(leftovers, 5)


def test_a_lost_index_is_reported_once_and_before_a_rebuild_that_fails_to_start(
    tmp_path: Any, monkeypatch: Any
) -> None:
    from api.chunking import HeuristicTokenCounter
    from api.dependencies import clear_dependency_caches
    from api.raw_documents import RawDocumentStore

    client = QdrantClient(":memory:")
    monkeypatch.setattr(recovery, "get_qdrant_client", lambda: client)
    monkeypatch.setattr(targets, "get_qdrant_client", lambda: client)
    monkeypatch.setattr(recovery, "get_token_counter", lambda: HeuristicTokenCounter())
    sent: list[str] = []
    monkeypatch.setattr(recovery, "notify", lambda event, text: sent.append(event))

    attempts: list[str] = []

    def refuses(*args: Any, **kwargs: Any) -> Any:
        attempts.append("rebuild")
        raise RuntimeError("the import thread is gone")

    monkeypatch.setattr(recovery, "start_rebuild", refuses)
    RawDocumentStore(str(tmp_path)).save("a.txt", b"Intro\nalpha")
    settings = make_test_settings(raw_document_dir=str(tmp_path), auto_rebuild_lost_index=True)
    clear_dependency_caches()
    monkeypatch.setattr("api.dependencies.get_app_settings", lambda: settings)
    reported: set[str] = set()
    # The rebuild couldn't start, but the loss was told first.
    recovery.check_for_lost_index(settings, reported)
    assert sent == ["index_lost"]
    # The periodic check doesn't tell it again while it lasts, but (pass 22) it does
    # try the rebuild again: it never started.
    assert recovery.check_for_lost_index(settings, reported) == ["default"]
    assert sent == ["index_lost"]
    assert attempts == ["rebuild", "rebuild"]
    monkeypatch.undo()
    clear_dependency_caches()


def test_the_lost_index_watch_checks_again_until_stopped(monkeypatch: Any) -> None:

    checks: list[int] = []
    monkeypatch.setattr(recovery, "LOST_INDEX_CHECK_SECONDS", 0.01)
    monkeypatch.setattr(recovery, "check_for_lost_index", lambda s, r: checks.append(1) or [])
    stop = threading.Event()
    thread = threading.Thread(target=recovery.watch_for_lost_index, args=(None, stop))
    thread.start()
    deadline = time.monotonic() + 5
    while len(checks) < 3 and time.monotonic() < deadline:
        time.sleep(0.01)
    stop.set()
    thread.join(5)
    assert len(checks) >= 3 and not thread.is_alive()


def test_the_lost_index_watch_ends_when_stopped_during_startup(
    monkeypatch: pytest.MonkeyPatch,
) -> None:

    checked: list[int] = []
    monkeypatch.setattr(recovery, "check_for_lost_index", lambda *a: checked.append(1))
    stop, resumed = threading.Event(), threading.Event()
    stop.set()
    started = time.monotonic()
    recovery.watch_for_lost_index(make_test_settings(), stop, resumed)
    assert checked == [] and time.monotonic() - started < 5
