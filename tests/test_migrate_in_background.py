"""Migration bundles written and read in the background, and downloaded in parts."""

from __future__ import annotations

import hashlib
import io
import zipfile
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import httpx
import pytest
from fastapi.testclient import TestClient
from qdrant_client import QdrantClient

from api.routes import migrate as migrate_routes
from tests.factories import make_test_settings
from tests.routes_http.support import hermetic_app, make_settings


def test_a_migration_bundle_can_be_written_in_the_background_and_downloaded(
    tmp_path: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    import json
    import zipfile

    from tests.helpers.servers import running_server
    from tests.routes_http.support import upload_and_wait, wait_until

    with running_server(monkeypatch, raw_document_dir=str(tmp_path / "raw")) as client:
        upload_and_wait(client, "a.txt", b"Intro\nalpha")
        started = client.post("/admin/migrate/export")
        assert started.status_code == 202, started.text
        import_id = started.json()["import_id"]
        wait_until(lambda: client.get(f"/documents/imports/{import_id}").json()["finished_at"])
        status = client.get(f"/documents/imports/{import_id}").json()
        assert (status["kind"], status["state"]) == ("migrate-export", "done"), status
        assert any("ready to download" in note for note in status["problems"])
        bundle = client.get(f"/admin/migrate/export/{import_id}")
        assert bundle.status_code == 200
        with zipfile.ZipFile(io.BytesIO(bundle.content)) as archive:
            names = [w["name"] for w in json.loads(archive.read("manifest.json"))["workspaces"]]
        assert names == ["default"]
        # A download removes nothing (the server can't know one arrived); DELETE does.
        path = f"/admin/migrate/export/{import_id}"
        assert client.get(path).status_code == 200
        assert client.delete(path).status_code == 204
        assert client.get(path).status_code == 404
        assert client.delete(path).status_code == 404


def test_docrag_migrate_pack_background_downloads_the_finished_bundle(
    tmp_path: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    import zipfile

    from cli.__main__ import main
    from cli.client import DocragClient
    from tests.helpers.servers import running_server
    from tests.routes_http.support import upload_and_wait

    with running_server(monkeypatch, raw_document_dir=str(tmp_path / "raw")) as client:
        upload_and_wait(client, "a.txt", b"Intro\nalpha")
        target = tmp_path / "server.zip"
        out = io.StringIO()
        code = main(
            ["migrate", "pack", str(target), "--background"],
            client=DocragClient("http://testserver", None, http=client),
            out=out,
        )
        assert code == 0, out.getvalue()
        assert "manifest.json" in zipfile.ZipFile(target).namelist()


def test_a_migration_bundle_is_not_copied_again_without_a_spool_directory(
    tmp_path: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    import api.routes.migrate as migrate_routes
    from tests.helpers.servers import packed_server, running_server
    from tests.routes_http.support import wait_until

    bundle = packed_server(tmp_path, monkeypatch)
    with running_server(monkeypatch, raw_document_dir=str(tmp_path / "new")) as client:

        def no_copy(*args: Any, **kwargs: Any) -> Any:
            raise AssertionError("copied the upload a second time")

        monkeypatch.setattr(migrate_routes, "spool_upload", no_copy)
        started = client.post("/admin/migrate/import", files={"file": ("b.zip", bundle)})
        assert started.status_code == 202, started.text
        import_id = started.json()["import_id"]
        wait_until(lambda: client.get(f"/documents/imports/{import_id}").json()["finished_at"])
        assert client.get(f"/documents/imports/{import_id}").json()["state"] == "done"
        wait_until(lambda: "a.txt" in client.get("/documents").json()["filenames"])


def test_a_backup_inside_a_migration_bundle_takes_the_bundles_own_entry_cap(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import api.restore as restore
    from api.restore import BackupImportError, restore_backup
    from tests.helpers.files import backup_zip

    monkeypatch.setattr(restore, "MAX_MEMBERS", 3)
    backup = backup_zip([f"d{i}.txt" for i in range(5)])
    queued: list[str] = []

    def run(max_members: int | None) -> None:
        restore_backup(
            io.BytesIO(backup),
            existing_filenames=set(),
            max_original_bytes=1 << 20,
            has_room=lambda size: True,
            enqueue=lambda name, *a, **k: queued.append(name) or {"job_id": name},  # type: ignore[func-returns-value]
            feedback_store=None,
            max_members=max_members,
        )

    with pytest.raises(BackupImportError, match="more than 3 entries"):
        run(None)  # an upload's cap
    run(100)  # a migration bundle's (MAX_MIGRATE_MEMBERS)
    assert len(queued) == 5


def test_a_bundle_download_resumes_with_a_range_and_is_checked(tmp_path: Path) -> None:
    import hashlib

    import httpx

    from cli.client import DocragClient, DocragError

    body = bytes(range(256)) * 400
    sha = hashlib.sha256(body).hexdigest()

    # The client: a cut connection resumed with a Range, then the checksum checked.
    calls: list[str | None] = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(request.headers.get("Range"))
        if len(calls) == 1:

            def cut() -> object:
                yield body[:1000]
                raise httpx.ReadError("connection reset")

            return httpx.Response(200, headers={"X-Content-SHA256": sha}, content=cut())
        start = int(request.headers["Range"].split("=")[1].rstrip("-"))
        return httpx.Response(206, headers={"X-Content-SHA256": sha}, content=body[start:])

    http = httpx.Client(base_url="http://x", transport=httpx.MockTransport(handler))
    client_ = DocragClient("http://x", None, http=http, sleep=lambda _: None)
    target = tmp_path / "out.zip"
    assert client_.download_resumable("/b", target) == len(body)
    assert target.read_bytes() == body and calls == [None, "bytes=1000-"]

    def wrong(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, headers={"X-Content-SHA256": "0" * 64}, content=body)

    bad = DocragClient(
        "http://x",
        None,
        http=httpx.Client(base_url="http://x", transport=httpx.MockTransport(wrong)),
    )
    try:
        bad.download_resumable("/b", tmp_path / "bad.zip")
        raise AssertionError("a bundle that doesn't match its checksum was accepted")
    except DocragError as exc:
        assert "checksum" in str(exc)
    assert not (tmp_path / "bad.zip").exists()


def test_docrag_migrate_pack_background_works_from_another_workspace(
    tmp_path: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    from cli.__main__ import main
    from cli.client import DocragClient
    from tests.helpers.servers import running_server
    from tests.routes_http.support import upload_and_wait

    with running_server(
        monkeypatch, raw_document_dir=str(tmp_path / "raw"), workspaces_enabled=True
    ) as client:
        upload_and_wait(client, "a.txt", b"Intro\nalpha")
        assert client.post("/workspaces", json={"name": "team"}).status_code == 201
        target = tmp_path / "server.zip"
        out = io.StringIO()
        code = main(
            ["migrate", "pack", str(target), "--background"],
            client=DocragClient("http://testserver", None, http=client, workspace="team"),
            out=out,
        )
        assert code == 0, out.getvalue()
        assert "manifest.json" in zipfile.ZipFile(target).namelist()


def test_only_the_newest_background_export_is_kept(tmp_path: Any) -> None:
    import api.routes.migrate as migrate_routes

    older, newer = tmp_path / "older.zip", tmp_path / "newer.zip"
    older.write_bytes(b"a")
    newer.write_bytes(b"b")
    migrate_routes._keep_export("older", older)
    migrate_routes._keep_export("newer", newer)
    assert not older.exists() and newer.exists()
    assert list(migrate_routes._background_exports) == ["newer"]
    migrate_routes._forget_export("newer")


def test_a_download_leaves_the_bundle_and_ranges_resume_it(tmp_path: Path) -> None:
    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    import api.routes.migrate as migrate_routes

    body = bytes(range(256)) * 400
    bundle = tmp_path / "bundle.zip"
    bundle.write_bytes(body)
    migrate_routes._keep_export("r23", bundle, hashlib.sha256(body).hexdigest())
    app = FastAPI()
    app.get("/b")(lambda: migrate_routes.migrate_export_download("r23"))
    try:
        with TestClient(app) as client:
            # A tail read (a zip tool reading the directory first) ends at the last byte.
            tail = client.get("/b", headers={"Range": "bytes=-100"})
            assert tail.status_code == 206 and tail.content == body[-100:]
            whole = client.get("/b")
            assert whole.content == body and "X-Content-SHA256" in whole.headers
            assert client.get("/b", headers={"Range": "bytes=100-"}).content == body[100:]
        assert bundle.exists()
    finally:
        migrate_routes._forget_export("r23")


def test_the_client_removes_the_servers_bundle_only_once_it_arrived_whole(
    tmp_path: Path,
) -> None:
    from cli.client import DocragClient, DocragError

    body = b"bundle" * 1000
    sha = hashlib.sha256(body).hexdigest()

    def client_for(served: bytes, calls: list[str]) -> DocragClient:
        def handler(request: httpx.Request) -> httpx.Response:
            calls.append(request.method)
            if request.method == "POST":
                return httpx.Response(202, json={"import_id": "x"})
            if request.method == "DELETE":
                return httpx.Response(204)
            if "/documents/imports/" in request.url.path:
                return httpx.Response(200, json={"state": "done", "finished_at": 1.0})
            return httpx.Response(200, headers={"X-Content-SHA256": sha}, content=served)

        http = httpx.Client(base_url="http://x", transport=httpx.MockTransport(handler))
        return DocragClient("http://x", None, http=http, sleep=lambda _: None)

    calls: list[str] = []
    client_for(body, calls).migrate_pack_in_background(tmp_path / "ok.zip")
    assert calls[-1] == "DELETE"

    calls = []
    with pytest.raises(DocragError, match=r"checksum.*kept in"):
        client_for(body[:-1], calls).migrate_pack_in_background(tmp_path / "bad.zip")
    assert "DELETE" not in calls
    assert (tmp_path / ".bad.zip.part").read_bytes() == body[:-1]


def test_a_cancelled_pack_stops_before_writing_a_workspace(tmp_path: Any) -> None:
    import threading

    from api.migrate import PackCancelled, pack

    cancel = threading.Event()
    cancel.set()
    target = SimpleNamespace(settings=make_test_settings(), raw_store=None)
    with pytest.raises(PackCancelled):
        pack(
            make_test_settings(),
            SimpleNamespace(),  # type: ignore[arg-type]
            [target],  # type: ignore[list-item]
            None,
            lambda _: {},
            None,
            tmp_path / "bundle.zip",
            cancel=cancel,
        )


def test_a_bundle_s_temporary_files_are_ones_the_startup_sweep_knows(
    tmp_path: Path,
) -> None:
    from api.migrate import _extract

    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        archive.writestr("workspaces/default/index.snapshot", b"points")
    with zipfile.ZipFile(buffer) as bundle:
        path = _extract(bundle, "workspaces/default/index.snapshot", tmp_path)

    assert path in set(tmp_path.glob("docrag-*.zip"))


def test_a_background_export_is_not_left_on_disk_when_the_server_stops(tmp_path: Path) -> None:
    """Its id is only remembered in memory: after a restart nothing could download it."""

    bundle = tmp_path / "docrag-migrate-x.zip"
    bundle.write_bytes(b"the whole server")
    with TestClient(hermetic_app(make_settings(), QdrantClient(":memory:"))):
        migrate_routes._keep_export("x", bundle)
        assert bundle.exists()
    try:
        assert not bundle.exists()
        assert migrate_routes._background_exports == {}
    finally:
        migrate_routes._forget_export("x")
