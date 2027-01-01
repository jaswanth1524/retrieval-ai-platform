"""Background imports: waiting for room, limits, cancelling and how they end."""

from __future__ import annotations

import threading
from pathlib import Path
from typing import Any

import grpc
import pytest
from qdrant_client import QdrantClient
from qdrant_client.http.exceptions import ResponseHandlingException

from api.dependencies import clear_dependency_caches
from api.ingest_jobs import ingest_error_type, job_error_message
from tests.routes_http.support import FakeInactiveRpcError, hermetic_app, make_settings, wait_until
from tests.test_pipeline import make_settings as pipeline_settings


def _zip_of(files: dict[str, bytes]) -> bytes:
    import io
    import zipfile

    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        for name, content in files.items():
            archive.writestr(name, content)
    return buffer.getvalue()


def test_a_zip_bigger_than_the_queue_is_imported_whole_in_the_background() -> None:
    from fastapi.testclient import TestClient

    clear_dependency_caches()
    # Room for two jobs at a time: the request alone would defer the rest.
    app = hermetic_app(make_settings(ingest_jobs_max_retained=2), QdrantClient(":memory:"))
    files = {f"doc{i}.txt": f"Intro\nalpha number {i}".encode() for i in range(6)}
    with TestClient(app) as client:
        started = client.post(
            "/documents/archive",
            files={"file": ("a.zip", _zip_of(files), "application/zip")},
            data={"background": "true"},
        )
        assert started.status_code == 202
        import_id = started.json()["import_id"]
        assert import_id and started.json()["deferred"] == []
        # Generous: imports run one at a time on a process-wide thread, and on a loaded
        # machine (a parallel run) 30 s was once not enough.
        wait_until(
            lambda: client.get(f"/documents/imports/{import_id}").json()["state"] == "done",
            timeout=90,
        )
        status = client.get(f"/documents/imports/{import_id}").json()
        assert status["queued"] == 6 and status["kind"] == "archive"
        wait_until(lambda: len(client.get("/documents").json()["filenames"]) == 6, timeout=90)
        # Listed (the registry is process-wide: an earlier test's import may be too).
        listed = [i["id"] for i in client.get("/documents/imports").json()["imports"]]
        assert import_id in listed
        assert client.delete(f"/documents/imports/{import_id}").status_code == 409
        assert client.get("/documents/imports/nope").status_code == 404
    clear_dependency_caches()


def test_an_import_waits_for_room_and_stops_when_cancelled() -> None:
    from api.imports import BackgroundImport, wait_for_room

    status = BackgroundImport("i", "archive", "a.zip", "", "c", 0.0)
    answers = iter([False, False, True])
    naps: list[float] = []
    assert wait_for_room(lambda size: next(answers), 10, status, sleep=naps.append)
    assert len(naps) == 2
    status.cancel.set()
    assert not wait_for_room(lambda size: False, 10, status, sleep=naps.append)
    assert status.state == "cancelling"


def test_a_backup_is_restored_in_the_background(tmp_path: object) -> None:
    import json
    from pathlib import Path

    from fastapi.testclient import TestClient

    backup = _zip_of(
        {
            "manifest.json": json.dumps(
                {
                    "manifest_version": 1,
                    "documents": [
                        {"filename": name, "original": f"originals/{name}", "tags": []}
                        for name in ("a.txt", "b.txt")
                    ],
                }
            ).encode(),
            "originals/a.txt": b"Intro\nalpha",
            "originals/b.txt": b"Intro\nbeta",
        }
    )
    clear_dependency_caches()
    target = hermetic_app(
        make_settings(raw_document_dir=str(Path(str(tmp_path)) / "raw2")), QdrantClient(":memory:")
    )
    with TestClient(target) as client:
        refused = client.post(
            "/import",
            files={"file": ("x.zip", _zip_of({"a.txt": b"x"}), "application/zip")},
            data={"background": "true"},
        )
        assert refused.status_code == 400  # no manifest: said now, not in the import
        started = client.post(
            "/import",
            files={"file": ("backup.zip", backup, "application/zip")},
            data={"background": "true"},
        ).json()
        import_id = started["import_id"]
        wait_until(
            lambda: client.get(f"/documents/imports/{import_id}").json()["state"] == "done",
            timeout=30,
        )
        final = client.get(f"/documents/imports/{import_id}").json()
        assert final["queued"] == 2, final
        wait_until(lambda: len(client.get("/documents").json()["filenames"]) == 2, timeout=30)
    clear_dependency_caches()


def test_an_import_that_ends_on_an_error_says_failed_and_one_never_run_cleans_up() -> None:
    import api.imports as imports

    def broken(status: imports.BackgroundImport) -> None:
        raise RuntimeError("the index can't be written")

    cleaned: list[str] = []
    failed = imports.start("restore", "b.zip", "", "c", broken, lambda: cleaned.append("ran"))
    wait_until(lambda: failed.finished_at is not None)
    assert failed.state == "failed" and "can't be written" in failed.problems[0]
    assert cleaned == ["ran"]

    import threading

    gate = threading.Event()
    first = imports.start("archive", "1.zip", "", "c", lambda status: gate.wait(5))
    queued = imports.start(
        "archive", "2.zip", "", "c", lambda status: None, lambda: cleaned.append("queued")
    )
    imports.shutdown()
    gate.set()
    # Never started: ended at shutdown, its spooled file removed.
    assert queued.finished_at is not None and "queued" in cleaned
    wait_until(lambda: first.finished_at is not None)


def test_a_background_import_leaves_room_for_interactive_work() -> None:
    from api.jobs import IngestBacklog

    backlog = IngestBacklog(max_bytes=1000, max_jobs=4)
    assert backlog.has_spare_room(900)  # an empty queue takes anything
    for _ in range(3):
        assert backlog.try_reserve(100)
    # Three of four places taken: an upload still fits, a background import waits.
    assert backlog.has_room(100) and not backlog.has_spare_room(100)
    backlog.release(100)
    assert backlog.has_spare_room(100) and not backlog.has_spare_room(600)


def test_an_import_waiting_behind_another_says_so_and_can_be_cancelled() -> None:
    import threading

    from api import imports
    from tests.routes_http.support import wait_until

    release = threading.Event()
    ran: list[str] = []
    first = imports.start("archive", "a.zip", "", "c", lambda s: release.wait(10))
    second = imports.start("archive", "b.zip", "", "c", lambda s: ran.append("b"))
    wait_until(lambda: first.state == "running")
    assert second.state == "waiting"
    second.cancel.set()
    release.set()
    wait_until(lambda: second.finished_at is not None)
    assert ran == [] and second.state == "cancelled"


def test_a_background_import_keeps_the_received_file_instead_of_copying_it(
    tmp_path: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    import api.routes.backup as backup_routes
    from tests.helpers.files import backup_zip
    from tests.helpers.servers import running_server
    from tests.routes_http.support import wait_until

    with running_server(monkeypatch, raw_document_dir=str(tmp_path / "raw")) as client:

        def no_copy(*args: Any, **kwargs: Any) -> Any:
            raise AssertionError("copied the upload a second time")

        monkeypatch.setattr(backup_routes, "spool_upload", no_copy)
        started = client.post(
            "/import",
            files={"file": ("b.zip", backup_zip(["a.txt", "b.txt"]))},
            data={"background": "true"},
        )
        assert started.status_code == 202, started.text
        import_id = started.json()["import_id"]
        wait_until(lambda: client.get(f"/documents/imports/{import_id}").json()["finished_at"])
        status = client.get(f"/documents/imports/{import_id}").json()
        assert status["state"] == "done" and status["queued"] == 2, status


def test_a_background_import_past_the_waiting_limit_is_refused(monkeypatch: Any) -> None:
    import pytest
    from fastapi import HTTPException

    from api import imports
    from api.storage import require_import_room

    monkeypatch.setattr(imports, "waiting_imports", lambda: 2)
    require_import_room(pipeline_settings(max_waiting_imports=3))
    require_import_room(pipeline_settings(max_waiting_imports=0))  # no limit
    with pytest.raises(HTTPException) as refused:
        require_import_room(pipeline_settings(max_waiting_imports=2))
    assert refused.value.status_code == 429
    assert refused.value.headers == {"Retry-After": "30"}


def test_every_background_import_route_checks_the_waiting_limit(monkeypatch: Any) -> None:
    from api import imports
    from tests.routes_http.support import keyed_client

    monkeypatch.setattr(imports, "waiting_imports", lambda: 99)
    zipped = {"file": ("a.zip", b"PK\x05\x06" + b"\x00" * 18, "application/zip")}
    with keyed_client("", max_waiting_imports=2) as client:
        assert (
            client.post("/documents/archive", files=zipped, data={"background": "true"}).status_code
            == 429
        )
        assert client.post("/import", files=zipped, data={"background": "true"}).status_code == 429


def test_cancelling_a_waiting_import_ends_it_at_once(tmp_path: Path) -> None:
    from api import imports

    imports.reopen()
    spooled = tmp_path / "queued.zip"
    spooled.write_bytes(b"x")
    release = threading.Event()
    ran: list[str] = []

    def hold(status: imports.BackgroundImport) -> None:
        release.wait(10)

    first = imports.start("archive", "first.zip", "", "c1", hold)
    wait_until(lambda: first.state == "running")
    second = imports.start(
        "archive", "queued.zip", "w", "c2", lambda s: ran.append("ran"), cleanup=spooled.unlink
    )
    assert second.state == "waiting" and imports.importing_into("c2")
    try:
        imports.cancel(second)
        assert second.finished_at is not None and second.state == "cancelled"
        assert not spooled.exists() and not imports.importing_into("c2")
        assert imports.waiting_imports() == 0
    finally:
        release.set()
        wait_until(lambda: first.finished_at is not None)
        imports.shutdown()
        imports.reopen()
    assert ran == []


@pytest.mark.usefixtures("fresh_caches")
def test_a_document_that_failed_because_qdrant_went_away_says_so() -> None:
    """The Qdrant client's own errors: they read "unexpected server error"."""

    dropped = FakeInactiveRpcError(grpc.StatusCode.UNAVAILABLE)
    for lost in (ResponseHandlingException(ConnectionError("x")), dropped):
        assert job_error_message(lost) == "The vector store is unavailable. Try again shortly."
        assert ingest_error_type(lost) == "vector_store_unavailable"
    assert "unexpected" in job_error_message(RuntimeError("/etc/secret"))
