"""Pass 20: features."""

from __future__ import annotations

from typing import Any

import pytest
from qdrant_client import QdrantClient

from api.startup import recovery, targets
from tests.factories import make_test_settings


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


def test_a_background_import_says_how_it_ended(monkeypatch: pytest.MonkeyPatch) -> None:
    import threading

    import api.imports as imports

    sent: list[tuple[str, str]] = []
    monkeypatch.setattr(imports, "notify", lambda event, text: sent.append((event, text)))
    done = threading.Event()

    def run(status: Any) -> None:
        status.queued = 3

    def failing(status: Any) -> None:
        status.failed = 1
        status.note("b.txt: not a document")

    imports.start("archive", "docs.zip", "", "c", run, cleanup=done.set)
    assert done.wait(5)
    imports.start("archive", "bad.zip", "legal", "c", failing)
    for _ in range(100):
        if len(sent) == 2:
            break
        threading.Event().wait(0.05)
    assert sent[0][0] == "import_finished" and "3 queued" in sent[0][1]
    assert sent[1][0] == "import_failed" and "workspace 'legal'" in sent[1][1]
    assert "b.txt: not a document" in sent[1][1]


def test_each_backup_is_handed_to_the_copy_command_and_a_failed_copy_fails_it(
    tmp_path: Any,
) -> None:
    import sys

    from api.scheduled_backup import copy_backup

    backup = tmp_path / "docrag-1.zip"
    backup.write_bytes(b"zip")
    copies = tmp_path / "offsite"
    copies.mkdir()
    script = tmp_path / "copy.py"
    script.write_text(
        "import shutil, sys\nshutil.copy(sys.argv[2], sys.argv[1])\n", encoding="utf-8"
    )
    ok = make_test_settings(backup_copy_command=f"{sys.executable} {script} {copies}")
    assert copy_backup(ok, backup) is None
    assert (copies / "docrag-1.zip").read_bytes() == b"zip"

    failing = make_test_settings(
        backup_copy_command=f"{sys.executable} -c 'import sys; sys.exit(3)'"
    )
    assert "exit 3" in (copy_backup(failing, backup) or "")
    missing = make_test_settings(backup_copy_command="/no/such/command")
    assert "could not run" in (copy_backup(missing, backup) or "")
    assert copy_backup(make_test_settings(), backup) is None


def test_wrong_keys_are_limited_even_with_the_rate_limit_off() -> None:
    from fastapi.testclient import TestClient

    from api.dependencies import clear_dependency_caches
    from tests.routes_http.support import hermetic_app
    from tests.routes_http.support import make_settings as route_settings

    clear_dependency_caches()
    settings = route_settings(api_key="right-key", failed_key_attempts_per_minute=3)
    with TestClient(hermetic_app(settings, QdrantClient(":memory:"))) as client:
        codes = [
            client.get("/documents", headers={"X-API-Key": "guess"}).status_code for _ in range(5)
        ]
        assert codes == [401, 401, 401, 429, 429]
        # Pass 37: past the limit no key is checked, the right one included, or the
        # limit only changed the status code of a wrong guess.
        assert client.get("/documents", headers={"X-API-Key": "right-key"}).status_code == 429
    clear_dependency_caches()


def test_a_page_added_from_a_url_can_be_kept_under_a_folder(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from fastapi.testclient import TestClient

    import api.routes.documents_url as documents_write
    from api.dependencies import clear_dependency_caches
    from api.url_fetch import FetchedDocument
    from tests.routes_http.support import hermetic_app, wait_until
    from tests.routes_http.support import make_settings as route_settings

    def fetched(url: str, settings: Any, **kwargs: Any) -> FetchedDocument:
        return FetchedDocument("policy.txt", b"Intro\nalpha", url)

    monkeypatch.setattr(documents_write, "fetch_document", fetched)
    clear_dependency_caches()
    app = hermetic_app(route_settings(url_ingest_enabled=True), QdrantClient(":memory:"))
    with TestClient(app) as client:
        accepted = client.post(
            "/documents/from-url",
            json={"url": "https://example.com/policy", "folder": "/handbook/2024/"},
        )
        assert accepted.status_code == 202, accepted.text
        assert accepted.json()["filename"] == "handbook/2024/policy.txt"
        wait_until(
            lambda: "handbook/2024/policy.txt" in client.get("/documents").json()["filenames"]
        )
        bad = client.post(
            "/documents/from-url", json={"url": "https://example.com/p", "folder": "../up"}
        )
        assert bad.status_code == 400
    clear_dependency_caches()


def test_a_failed_copy_fails_the_backup_after_the_export_lock_is_released(
    tmp_path: Any,
) -> None:
    import sys
    import threading
    import time

    from api.raw_documents import RawDocumentStore
    from api.repository import VectorRepository
    from api.scheduled_backup import ScheduledBackup, WorkspaceTarget

    lock = threading.Lock()
    held: list[bool] = []
    script = tmp_path / "copy.py"
    script.write_text("import sys\nsys.exit(4)\n", encoding="utf-8")
    settings = make_test_settings(
        raw_document_dir=str(tmp_path / "raw"),
        backup_dir=str(tmp_path / "backups"),
        backup_copy_command=f"{sys.executable} {script}",
    )
    store = RawDocumentStore(str(tmp_path / "raw"))
    store.save("a.txt", b"Intro\nalpha")
    backup = ScheduledBackup(
        settings,
        VectorRepository(QdrantClient(":memory:")),
        lambda: [WorkspaceTarget(settings, store)],
        None,
        lock,
        clock=time.time,
    )
    import api.scheduled_backup as scheduled

    real = scheduled.copy_backup

    def watching(s: Any, path: Any) -> Any:
        held.append(lock.locked())
        return real(s, path)

    scheduled.copy_backup = watching  # type: ignore[assignment]
    try:
        assert backup.run_once()
    finally:
        scheduled.copy_backup = real  # type: ignore[assignment]
    assert held == [False]
    assert backup.last is not None and not backup.last.ok
    assert "exit 4" in (backup.last.error or "")
