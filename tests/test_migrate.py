"""The whole server as one bundle (``docrag migrate pack`` / ``unpack``)."""

from __future__ import annotations

import hashlib
import io
import json
import threading
import time
import zipfile
from pathlib import Path
from typing import Any

import httpx
import pytest

from api import imports
from api.audit_log import AuditEntry, AuditLog
from api.dependencies import get_audit_log
from api.migrate import MIGRATE_VERSION, can_use_snapshot, embedding_setup
from tests.factories import make_test_settings
from tests.helpers.keys import ALICE, CAROL, keys_file
from tests.helpers.servers import packed_server, running_server
from tests.routes_http.support import keyed_client, upload_and_wait, wait_until


def test_a_bundle_holds_every_workspace_and_unpacks_on_a_fresh_server(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    bundle = packed_server(tmp_path, monkeypatch)
    with zipfile.ZipFile(io.BytesIO(bundle)) as archive:
        manifest = json.loads(archive.read("manifest.json"))
        assert manifest["migrate_version"] == MIGRATE_VERSION
        assert [w["name"] for w in manifest["workspaces"]] == ["default", "legal"]
        # The embedded Qdrant of tests makes no snapshots: originals only.
        assert [w["snapshot"] for w in manifest["workspaces"]] == [None, None]
        assert manifest["workspaces"][1]["settings"] == {"rerank_min_score": 0.3}
        assert "workspaces/legal/backup.zip" in archive.namelist()

    with running_server(
        monkeypatch, raw_document_dir=str(tmp_path / "new-raw"), workspaces_enabled=True
    ) as new:
        started = new.post("/admin/migrate/import", files={"file": ("bundle.zip", bundle)})
        assert started.status_code == 202, started.text
        assert started.json()["workspaces"] == ["default", "legal"]
        import_id = started.json()["import_id"]
        wait_until(lambda: new.get(f"/documents/imports/{import_id}").json()["finished_at"])
        status = new.get(f"/documents/imports/{import_id}").json()
        assert (status["kind"], status["state"], status["queued"]) == ("migrate", "done", 2)
        assert any("indexed from its originals" in note for note in status["problems"])

        wait_until(lambda: new.get("/documents").json()["filenames"] == ["a.txt"])
        assert new.get("/documents").json()["tags"] == {"a.txt": ["hr"]}
        legal = {"X-Workspace": "legal"}
        assert new.get("/workspaces").json()["workspaces"] == ["legal"]
        wait_until(
            lambda: new.get("/documents", headers=legal).json()["filenames"] == ["contract.txt"]
        )
        own = new.get("/workspaces/legal/settings").json()
        assert own["settings"]["rerank_min_score"] == 0.3
        assert new.get("/documents/contract.txt/original", headers=legal).content == (
            b"Intro\nthe contract"
        )


def test_a_workspace_is_left_out_where_workspaces_are_off_and_a_bad_file_is_refused(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    bundle = packed_server(tmp_path, monkeypatch)
    with running_server(monkeypatch) as new:
        started = new.post("/admin/migrate/import", files={"file": ("bundle.zip", bundle)})
        import_id = started.json()["import_id"]
        wait_until(lambda: new.get(f"/documents/imports/{import_id}").json()["finished_at"])
        status = new.get(f"/documents/imports/{import_id}").json()
        assert status["failed"] == 1
        assert any("workspaces are off here" in note for note in status["problems"])
        wait_until(lambda: new.get("/documents").json()["filenames"] == ["a.txt"])

        not_zip = new.post("/admin/migrate/import", files={"file": ("x.zip", b"nope")})
        assert not_zip.status_code == 400
        plain = io.BytesIO()
        with zipfile.ZipFile(plain, "w") as archive:
            archive.writestr("manifest.json", json.dumps({"manifest_version": 1, "documents": []}))
        backup = new.post("/admin/migrate/import", files={"file": ("b.zip", plain.getvalue())})
        assert backup.status_code == 400 and "migration manifest" in backup.json()["detail"]


def test_a_snapshot_is_used_only_for_the_same_embedding_setup_into_an_empty_workspace() -> None:
    settings = make_test_settings()
    manifest = {"embedding": embedding_setup(settings)}
    assert can_use_snapshot(manifest, settings, 0) is None
    assert "already holds documents" in str(can_use_snapshot(manifest, settings, 3))
    other = settings.model_copy(update={"embedding_model_tag": "another-model-v2"})
    assert "embedding setup" in str(can_use_snapshot(manifest, other, 0))


def test_originals_from_a_bundle_are_stored_under_their_write_lock(
    tmp_path: Path, monkeypatch: Any
) -> None:
    import contextlib
    import json
    import zipfile

    import api.migrate as migrate
    from api.raw_documents import RawDocumentStore

    held: list[str] = []

    @contextlib.contextmanager
    def lock(key: str) -> Any:
        held.append(key)
        yield

    monkeypatch.setattr(migrate, "filename_write_lock", lock)
    backup = tmp_path / "b.zip"
    with zipfile.ZipFile(backup, "w") as archive:
        document = {"filename": "a.txt", "original": "originals/a.txt"}
        archive.writestr(
            "manifest.json", json.dumps({"manifest_version": 1, "documents": [document]})
        )
        archive.writestr("originals/a.txt", "Intro\nalpha")
    store = RawDocumentStore(str(tmp_path / "raw"))
    stored = migrate.store_originals(
        backup, store, 1 << 20, None, "team", lock_key=lambda name: f"team\x1f{name}"
    )
    assert stored == 1 and held == ["team\x1fa.txt"]
    assert store.read("a.txt") == b"Intro\nalpha"


def test_an_older_server_is_refused_before_anything_is_restored() -> None:
    from cli.client import DocragClient, DocragError

    calls: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(request.url.path)
        return httpx.Response(200, json={"status": "ok", "version": "0.2.0"})

    http = httpx.Client(base_url="http://x", transport=httpx.MockTransport(handler))
    client = DocragClient("http://x", None, http=http)
    with pytest.raises(DocragError, match="Nothing was sent"):
        client.require_feature("restore_dry_run", "a restore dry run")
    assert calls == ["/health"]


def test_a_bundles_originals_dont_replace_a_newer_upload(tmp_path: Path) -> None:
    from api.migrate import _newer_here
    from api.raw_documents import RawDocumentStore

    store = RawDocumentStore(tmp_path)
    store.save("a.txt", b"version two")
    indexed = hashlib.sha256(b"version two").hexdigest()
    assert _newer_here(store, "a.txt", b"version one", lambda _: indexed)
    # The bundle's own content is what is indexed: it is stored.
    assert not _newer_here(
        store, "a.txt", b"version one", lambda _: hashlib.sha256(b"version one").hexdigest()
    )
    # Nothing indexed, or a stored original that isn't what is indexed.
    assert not _newer_here(store, "a.txt", b"version one", lambda _: None)
    assert not _newer_here(store, "a.txt", b"version one", lambda _: "f" * 64)


def test_a_snapshot_is_not_recovered_over_a_workspace_with_work_in_flight(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from types import SimpleNamespace

    import api.routes.migrate as migrate_routes
    from api.ingestion import ClosedForWorkError, IngestSequencer
    from tests.factories import make_test_settings

    # A sequencer of its own: other tests' queued jobs must not count here.
    ingest_sequencer = IngestSequencer()
    monkeypatch.setattr(migrate_routes, "ingest_sequencer", ingest_sequencer)
    settings = make_test_settings()
    target: Any = SimpleNamespace(settings=settings)
    seen: list[str] = []

    class Client:
        def count(self, **_: Any) -> Any:
            # While the workspace is closed, nothing new is admitted.
            with pytest.raises(ClosedForWorkError):
                ingest_sequencer.admit("during.txt")
            seen.append("counted")
            return SimpleNamespace(count=3)

    server: Any = SimpleNamespace(client=Client(), settings=settings)
    sequence = ingest_sequencer.admit("queued.txt")
    try:
        reason = migrate_routes._recover_closed(None, {}, server, target, "", 0)  # type: ignore[arg-type]
        assert reason == "documents were being indexed or deleted here" and not seen
    finally:
        ingest_sequencer.release("queued.txt")
    assert sequence
    reason = migrate_routes._recover_closed(None, {}, server, target, "", 0)  # type: ignore[arg-type]
    assert reason == "3 passage(s) were indexed here meanwhile" and seen == ["counted"]
    # Reopened on every path.
    ingest_sequencer.admit("after.txt")
    ingest_sequencer.release("after.txt")


def test_a_bundle_member_bigger_than_the_free_disk_is_refused(
    tmp_path: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    import shutil
    import zipfile
    from collections import namedtuple

    import api.migrate as migrate

    bundle_path = tmp_path / "b.zip"
    with zipfile.ZipFile(bundle_path, "w") as bundle:
        bundle.writestr("workspaces/a/snapshot", b"x" * 4096)
    usage = namedtuple("usage", "total used free")
    monkeypatch.setattr(shutil, "disk_usage", lambda _: usage(10, 9, 1))
    with zipfile.ZipFile(bundle_path) as bundle, pytest.raises(migrate.MigrateError, match="free"):
        migrate._extract(bundle, "workspaces/a/snapshot", tmp_path)
    assert not [p for p in tmp_path.iterdir() if p.name.startswith("docrag-migrate-")]


def test_a_migration_unpacking_keeps_workspaces_from_being_deleted() -> None:
    from api import imports

    imports.reopen()
    release = threading.Event()
    started = imports.start(
        "migrate", "bundle.zip", "", "docrag_documents", lambda s: release.wait(10)
    )
    try:
        wait_until(lambda: started.state == "running")
        assert imports.migrating()
    finally:
        release.set()
        wait_until(lambda: started.finished_at is not None)
        imports.shutdown()
        imports.reopen()
    assert not imports.migrating()


def _finished(client: Any, import_id: str) -> dict[str, Any]:
    wait_until(lambda: client.get(f"/documents/imports/{import_id}").json()["finished_at"])
    status: dict[str, Any] = client.get(f"/documents/imports/{import_id}").json()
    return status


def test_a_move_names_and_counts_the_documents_it_left_out(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    with running_server(monkeypatch, raw_document_dir=str(tmp_path / "old")) as old:
        upload_and_wait(old, "small.txt", b"Intro\nalpha")
        upload_and_wait(old, "big.txt", b"Intro\n" + b"beta " * 400)
        upload_and_wait(old, "lost.txt", b"Intro\ngamma")
        (tmp_path / "old" / "lost.txt").unlink()
        bundle = old.get("/admin/migrate/export").content

    with running_server(
        monkeypatch, raw_document_dir=str(tmp_path / "new"), max_upload_bytes=1000
    ) as new:
        started = new.post("/admin/migrate/import", files={"file": ("bundle.zip", bundle)})
        status = _finished(new, started.json()["import_id"])

    assert status["queued"] == 1
    # A move that leaves documents behind isn't a success.
    assert status["failed"] == 2
    notes = "\n".join(status["problems"])
    assert "default: big.txt: refused" in notes
    assert "default: lost.txt: the backup holds no original of it" in notes


def test_a_move_keeps_the_settings_a_workspace_already_has(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    bundle = packed_server(tmp_path, monkeypatch)
    with running_server(
        monkeypatch, raw_document_dir=str(tmp_path / "new"), workspaces_enabled=True
    ) as new:
        assert new.post("/workspaces", json={"name": "legal"}).status_code in (200, 201)
        new.put("/workspaces/legal/settings", json={"rerank_min_score": 0.9}).raise_for_status()
        started = new.post("/admin/migrate/import", files={"file": ("bundle.zip", bundle)})
        status = _finished(new, started.json()["import_id"])
        own = new.get("/workspaces/legal/settings").json()["settings"]

    assert own["rerank_min_score"] == 0.9
    assert any("legal: kept the settings" in note for note in status["problems"])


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
        api_keys_file=keys_file(tmp_path),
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
