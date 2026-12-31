"""Pass 47: half-indexed documents, backups, restarts and limited keys (each test fails on
the code before)."""

from __future__ import annotations

import io
import json
import threading
import time
from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any

import httpx
import pytest
from fastapi.testclient import TestClient
from qdrant_client import QdrantClient

from api import imports
from api.audit_log import AuditEntry, AuditLog
from api.chunking import HeuristicTokenCounter
from api.dependencies import clear_dependency_caches, get_audit_log
from api.documents import DocumentSource
from api.embeddings import EmbeddingError
from api.ingest_service import IngestService
from api.jobs import SqliteIngestJobStore
from api.metrics import backup_last_ok
from api.repository import VectorRepository
from api.restore import BackupCheck
from api.routes.documents_url import _names_and_sources
from api.scheduled_backup import ScheduledBackup, backups_in, load_check, save_check
from api.settings import AppSettings
from api.startup import loops, recovery, targets, watchers
from cli.__main__ import main as cli_main
from cli.client import DocragClient
from cli.document_commands import sync_tag
from tests.factories import let_indexing_finish
from tests.routes_http.support import (
    FakeEmbeddingProvider,
    hermetic_app,
    keyed_client,
    make_settings,
)
from tests.test_pass24_keys import ALICE, CAROL, _keys_file
from tests.test_scheduled_backup import _setup as backup_setup
from tests.test_url_refresh import _setup as refresh_setup

LONG = b"Intro\n" + b"\n\n".join(b"Paragraph %d " % n + b"word " * 60 for n in range(12))


@pytest.fixture
def executor() -> Iterator[ThreadPoolExecutor]:
    with ThreadPoolExecutor(max_workers=1) as pool:
        yield pool


def _cut_off(client: QdrantClient, settings: AppSettings, name: str) -> None:
    """Only ``name``'s first passage left: Qdrant went away part way through its write."""

    points, _ = client.scroll(settings.qdrant_collection, limit=10_000, with_payload=True)
    held = [point.id for point in points if (point.payload or {}).get("filename") == name]
    assert len(held) > 1
    client.delete(settings.qdrant_collection, points_selector=held[1:])


# ---- A1: a half-indexed document isn't current --------------------------------------------


def _half_indexed(name: str = "long.txt") -> tuple[QdrantClient, VectorRepository, AppSettings]:
    settings = make_settings()
    client = QdrantClient(":memory:")
    repository = VectorRepository(client)
    IngestService(repository, FakeEmbeddingProvider(), settings, HeuristicTokenCounter()).ingest(
        name,
        LONG,
        uploaded_at=1000.0,
        source=DocumentSource(f"https://example.com/{name}", '"v1"', "yesterday"),
    )
    _cut_off(client, settings, name)
    return client, repository, settings


def test_a_half_indexed_page_is_not_asked_for_conditionally() -> None:
    _, repository, settings = _half_indexed()

    meta = repository.document_metadata(settings, "long.txt")

    assert meta is not None and meta.incomplete
    assert (meta.source_etag, meta.source_last_modified) == (None, None)
    _, pages = _names_and_sources(repository, settings)
    assert pages["https://example.com/long.txt"].uploaded_at is None


def test_a_refresh_finishes_a_half_indexed_page(executor: ThreadPoolExecutor) -> None:
    repository, settings, remote, refresher, clock, jobs = refresh_setup(executor)
    url = "https://example.com/a.txt"
    remote.pages[url] = (LONG, '"v2"')
    clock.now += 3600
    refresher.run_once()
    _wait_for_jobs(jobs)
    _cut_off(repository._client, settings, "a.txt")
    clock.now += 3600

    refresher.run_once()
    _wait_for_jobs(jobs)

    meta = repository.document_metadata(settings, "a.txt")
    assert meta is not None and not meta.incomplete


def _wait_for_jobs(jobs: Any) -> None:
    deadline = time.monotonic() + 10
    while jobs.list_active(""):
        assert time.monotonic() < deadline
        time.sleep(0.01)
    let_indexing_finish()


def test_the_folder_watcher_reads_a_half_indexed_file_again(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    client, _, _ = _half_indexed()
    monkeypatch.setattr(targets, "get_qdrant_client", lambda: client)
    monkeypatch.setattr(watchers, "get_qdrant_client", lambda: client)
    monkeypatch.setattr(targets, "get_embedding_provider", lambda: FakeEmbeddingProvider())
    monkeypatch.setattr(watchers, "get_embedding_provider", lambda: FakeEmbeddingProvider())
    monkeypatch.setattr(watchers, "get_token_counter", lambda: HeuristicTokenCounter())
    seen: list[Any] = []

    class Watcher:
        def __init__(self, settings: Any, list_indexed: Any, *args: Any, **kwargs: Any) -> None:
            seen.append(list_indexed)

        def start(self) -> None:
            pass

    monkeypatch.setattr(watchers, "FolderWatcher", Watcher)
    settings = make_settings(watch_dir=str(tmp_path))
    watchers.start_folder_watcher(settings)

    assert seen[0]() == {"long.txt": None}
    # Being written right now is not cut off.
    monkeypatch.setattr(watchers, "indexing_now", lambda _: {"long.txt"})
    assert seen[0]() == {"long.txt": 1000.0}


@pytest.fixture
def server(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[tuple[Any, QdrantClient]]:
    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path / "cache"))
    clear_dependency_caches()
    qdrant = QdrantClient(":memory:")
    with TestClient(hermetic_app(make_settings(), qdrant)) as http:
        yield DocragClient("http://testserver", None, http=http, sleep=lambda _: None), qdrant
    clear_dependency_caches()


def _run(client: DocragClient, *argv: str) -> tuple[int, str]:
    out = io.StringIO()
    return cli_main(list(argv), client=client, out=out), out.getvalue()


def test_sync_sends_a_half_indexed_file_again(
    server: tuple[DocragClient, QdrantClient], tmp_path: Path
) -> None:
    client, qdrant = server
    folder = tmp_path / "docs"
    folder.mkdir()
    (folder / "long.txt").write_bytes(LONG)
    assert _run(client, "sync", str(folder))[0] == 0
    _cut_off(qdrant, make_settings(), "long.txt")
    assert client.documents()["incomplete_filenames"] == ["long.txt"]

    code, said = _run(client, "sync", str(folder))

    assert code == 0 and "1 sent, 0 unchanged" in said
    assert client.documents()["incomplete_filenames"] == []


# ---- A2 and A3: what a drill and a copy found ----------------------------------------------


def test_a_verify_keeps_what_the_drill_and_the_copy_found(tmp_path: Path) -> None:
    backup, _, _ = backup_setup(tmp_path)
    (path,) = backup.run_once()
    save_check(path, BackupCheck(documents=1, originals=1, drill_ok=False, copied=False))
    clear_dependency_caches()
    settings = make_settings(backup_dir=str(tmp_path / "backups"))
    with TestClient(hermetic_app(settings, QdrantClient(":memory:"))) as http:
        answer = http.post(f"/backups/{path.name}/verify").json()
        (listed,) = http.get("/backups").json()["backups"]
    clear_dependency_caches()

    assert answer["ok"] and "copied" not in answer
    kept = load_check(path)
    assert kept is not None and (kept.drill_ok, kept.copied) == (False, False)
    assert not kept.restorable
    assert listed["problems"] == ["its restore drill failed"]


def _copying(tmp_path: Path, command: str) -> ScheduledBackup:
    backup, clock, lock = backup_setup(tmp_path)
    settings = backup._targets()[0].settings.model_copy(update={"backup_copy_command": command})
    targets = [
        type(target)(settings, target.raw_store, target.queue) for target in backup._targets()
    ]
    return ScheduledBackup(settings, backup._repository, lambda: targets, None, lock, clock=clock)


def test_a_backup_whose_copy_failed_is_copied_after_a_restart(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    copied: list[str] = []
    outcome: list[str | None] = ["the disk is full"]

    def copy(settings: AppSettings, path: Path) -> str | None:
        copied.append(path.name)
        return outcome[0]

    monkeypatch.setattr("api.scheduled_backup.copy_backup", copy)
    before = _copying(tmp_path, "cp {file} /elsewhere/")
    (path,) = before.run_once()
    assert before.failing() == ["default"]
    copied.clear()

    restarted = _copying(tmp_path, "cp {file} /elsewhere/")
    outcome[0] = None
    assert restarted.run_once() == []  # not due yet

    assert copied == [path.name]
    assert restarted.failing() == []
    check = load_check(path)
    assert check is not None and check.copied is True


# ---- E1: a listing that failed once --------------------------------------------------------


def test_one_failed_listing_does_not_leave_backups_failing(tmp_path: Path) -> None:
    backup, _, _ = backup_setup(tmp_path)
    backup.run_once()
    good, last = backup._targets, backup.last

    def down() -> Any:
        raise ConnectionError("qdrant")

    backup._targets = down
    backup.run_once()
    backup.run_once()
    assert backup.failing() == ["default"]
    backup._targets = good
    assert backup.run_once() == []  # nothing due

    assert backup.failing() == [] and backup.last == last
    assert backup_last_ok.labels(workspace="default")._value.get() == 1


# ---- A4, A5 and A6: a restart while something isn't there yet ------------------------------


def _no_models(monkeypatch: pytest.MonkeyPatch) -> None:
    def no_model() -> Any:
        raise EmbeddingError("could not be loaded")

    monkeypatch.setattr(loops, "get_qdrant_client", lambda: QdrantClient(":memory:"))
    monkeypatch.setattr(recovery, "get_qdrant_client", lambda: QdrantClient(":memory:"))
    monkeypatch.setattr(targets, "get_qdrant_client", lambda: QdrantClient(":memory:"))
    monkeypatch.setattr(watchers, "get_qdrant_client", lambda: QdrantClient(":memory:"))
    monkeypatch.setattr(loops, "get_embedding_provider", no_model)
    monkeypatch.setattr(recovery, "get_embedding_provider", no_model)
    monkeypatch.setattr(targets, "get_embedding_provider", no_model)
    monkeypatch.setattr(watchers, "get_embedding_provider", no_model)
    monkeypatch.setattr(loops, "get_token_counter", lambda: HeuristicTokenCounter())
    monkeypatch.setattr(recovery, "get_token_counter", lambda: HeuristicTokenCounter())
    monkeypatch.setattr(watchers, "get_token_counter", lambda: HeuristicTokenCounter())


def test_an_interrupted_import_is_kept_while_the_model_cant_load(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    clear_dependency_caches()
    _no_models(monkeypatch)
    spool = imports.spool_upload(io.BytesIO(b"zip"), "docrag-import-", tmp_path)
    record = imports.remember(tmp_path, {"kind": "archive", "name": "corpus.zip"}, spool)

    assert recovery.resume_imports(make_settings(import_spool_dir=str(tmp_path))) == []

    assert spool.exists() and record.exists()
    clear_dependency_caches()


def test_backups_go_on_while_the_model_cant_load(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    clear_dependency_caches()
    _no_models(monkeypatch)
    monkeypatch.setattr(ScheduledBackup, "start", lambda self: None)
    backup = loops.start_scheduled_backup(
        make_settings(backup_dir=str(tmp_path / "backups"), backup_interval_hours=1)
    )

    assert len(backup.run_once()) == 1
    assert len(backups_in(tmp_path / "backups" / "default")) == 1
    clear_dependency_caches()


def test_interrupted_jobs_wait_for_a_qdrant_still_starting(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = str(tmp_path / "jobs.db")
    before = SqliteIngestJobStore(path, max_retained=10)
    job = before.create("guide.txt", kind="reindex")
    before.update(job.id, state="embedding")
    restarted = SqliteIngestJobStore(path, max_retained=10)
    tries: list[int] = []

    class Starting:
        def get_collections(self) -> list[str]:
            tries.append(1)
            if len(tries) < 3:
                raise ConnectionError("still starting")
            return []

    def reindex_from_original(filename: str, *args: Any) -> Any:
        if len(tries) < 3:
            raise ConnectionError("still starting")
        return type("Accepted", (), {"job_id": "new"})()

    monkeypatch.setattr(recovery, "get_ingest_job_store", lambda: restarted)
    monkeypatch.setattr(targets, "get_ingest_job_store", lambda: restarted)
    monkeypatch.setattr(recovery, "reindex_from_original", reindex_from_original)
    monkeypatch.setattr(recovery, "get_qdrant_client", lambda: Starting())
    monkeypatch.setattr(targets, "get_qdrant_client", lambda: Starting())
    monkeypatch.setattr(recovery, "get_token_counter", lambda: HeuristicTokenCounter())
    monkeypatch.setattr(recovery, "get_embedding_provider", lambda: FakeEmbeddingProvider())
    monkeypatch.setattr(targets, "get_embedding_provider", lambda: FakeEmbeddingProvider())
    monkeypatch.setattr(threading.Event, "wait", lambda self, timeout=None: self.is_set())

    assert recovery.requeue_interrupted_jobs(make_settings(job_store_backend="sqlite")) == ["new"]


# ---- A7: commands that deleted what they shouldn't ------------------------------------------


@pytest.mark.parametrize(
    "argv",
    [
        ("backup", "delete", "docrag-20260101-000000.zip", "--dry-run"),
        ("backup", "run", "--dry-run"),
        ("backup", "verify", "docrag-20260101-000000.zip", "--only", "a.txt"),
    ],
)
def test_backup_flags_of_restore_are_refused_elsewhere(
    argv: tuple[str, ...], capsys: pytest.CaptureFixture[str]
) -> None:
    sent: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        sent.append(f"{request.method} {request.url.path}")
        return httpx.Response(200, json={})

    client = DocragClient("http://srv", None, transport=httpx.MockTransport(handler))

    assert _run(client, *argv)[0] == 2
    assert sent == []
    assert "restore only" in capsys.readouterr().err


def test_a_failed_upload_does_not_make_a_document_the_syncs_own(
    server: tuple[DocragClient, QdrantClient], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    client, _ = server
    folder = tmp_path / "docs"
    folder.mkdir()
    (tmp_path / "guide.txt").write_text("Intro\nuploaded by hand")
    assert _run(client, "ingest", str(tmp_path / "guide.txt"))[0] == 0
    (folder / "guide.txt").write_bytes(b"\x00\x01\x02")  # not text: refused

    code, said = _run(client, "sync", str(folder), "--adopt", "--json")

    assert code == 1
    assert json.loads(said)["sent"] == 0
    assert sync_tag(folder) not in client.documents()["tags"].get("guide.txt", [])


# ---- A8: a key for some workspaces and moves of the whole server ---------------------------


def test_a_limited_key_neither_sees_nor_stops_a_move_of_the_server(tmp_path: Path) -> None:
    log = AuditLog(str(tmp_path / "audit.sqlite"), 1000)
    log.add(
        AuditEntry(
            time.time(), "default", "admin.migrate_export", "full", None, {"workspaces": ["legal"]}
        )
    )
    release = threading.Event()

    def move(status: Any) -> None:
        status.problems.append("legal: kept the settings it has")
        release.wait(10)

    with keyed_client(
        "shared",
        extra_overrides={get_audit_log: lambda: log},
        api_keys_file=_keys_file(tmp_path),
        workspaces_enabled=True,
    ) as client:
        started = imports.start("migrate", "bundle.zip", "", "docs", move)
        limited, whole = {"X-API-Key": CAROL}, {"X-API-Key": ALICE}
        path = f"/documents/imports/{started.id}"
        try:
            assert client.get("/documents/imports", headers=limited).json()["imports"] == []
            assert client.get(path, headers=limited).status_code == 404
            assert client.delete(path, headers=limited).status_code == 404
            assert client.get(path, headers=whole).status_code == 200
            (seen,) = client.get("/admin/audit", headers=limited).json()["entries"]
            assert seen["fields"] == {}
            (seen,) = client.get("/admin/audit", headers=whole).json()["entries"]
            assert seen["fields"] == {"workspaces": ["legal"]}
        finally:
            release.set()


# ---- A9: the eval harness and another server's key -----------------------------------------


def test_the_eval_harness_never_falls_back_to_another_servers_key(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from eval import harness

    monkeypatch.setenv("DOCRAG_API_KEY", "production-key")
    monkeypatch.delenv("STAGING_KEY", raising=False)
    sent: list[str | None] = []

    class Recorder(DocragClient):
        def __init__(self, url: str, key: str | None = None) -> None:
            def handler(request: httpx.Request) -> httpx.Response:
                sent.append(request.headers.get("X-API-Key"))
                return httpx.Response(200, json={"queries": []})

            super().__init__(url, key, transport=httpx.MockTransport(handler))

    monkeypatch.setattr("cli.client.DocragClient", Recorder)
    harness.main(
        [
            "from-queries",
            "--server",
            "http://staging",
            "--key-env",
            "STAGING_KEY",
            "--output",
            str(tmp_path / "out.jsonl"),
        ]
    )

    assert sent and set(sent) == {None}
