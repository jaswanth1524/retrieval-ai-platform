"""restore_backup's guards against an untrusted zip: entry count, names, damage, sizes."""

from __future__ import annotations

import io
import json
import zipfile
from collections.abc import Sequence
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from fastapi.testclient import TestClient
from qdrant_client import QdrantClient

from api import restore
from api.dependencies import clear_dependency_caches
from api.documents import DocumentSource
from api.export import MANIFEST_VERSION
from api.feedback import Feedback
from api.repository import VectorRepository
from api.restore import BackupImportError, restore_backup
from api.scheduled_backup import ScheduledBackup
from api.schemas import DocumentJobAcceptedResponse
from tests.helpers.backup_admin import (
    Clock,
    admin,  # noqa: F401 - the fixture
)
from tests.helpers.files import backup_zip
from tests.routes_http.support import hermetic_app, make_settings, upload_and_wait, wait_for_job
from tests.test_pipeline import StaticEmbeddingProvider, make_embedding
from tests.test_pipeline import make_settings as pipeline_settings


def _document(name: str, original: str | None = None) -> dict[str, Any]:
    return {"filename": name, "original": original if original is not None else f"originals/{name}"}


def _zip(documents: list[dict[str, Any]], members: dict[str, bytes]) -> io.BytesIO:
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", compression=zipfile.ZIP_DEFLATED) as archive:
        archive.writestr(
            "manifest.json",
            json.dumps({"manifest_version": MANIFEST_VERSION, "documents": documents}),
        )
        for name, data in members.items():
            archive.writestr(name, data)
    buffer.seek(0)
    return buffer


class Recorder:
    def __init__(self) -> None:
        self.queued: list[tuple[str, bytes]] = []
        self.sources: dict[str, DocumentSource | None] = {}

    def enqueue(
        self,
        name: str,
        content: bytes,
        uploaded_at: float | None,
        tags: tuple[str, ...],
        source: DocumentSource | None,
        watched_from: str | None = None,
    ) -> DocumentJobAcceptedResponse:
        self.queued.append((name, content))
        self.sources[name] = source
        return DocumentJobAcceptedResponse(job_id=f"job-{name}", filename=name, state="queued")


def _restore(upload: io.BytesIO, recorder: Recorder, **kwargs: Any) -> restore.ImportOutcome:
    return restore_backup(
        upload,
        existing_filenames=kwargs.pop("existing", set()),
        max_original_bytes=kwargs.pop("max_bytes", 1_000_000),
        has_room=lambda size: True,
        enqueue=recorder.enqueue,
        feedback_store=kwargs.pop("feedback_store", None),
    )


def test_an_archive_with_too_many_entries_is_refused(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(restore, "MAX_MEMBERS", 3)
    upload = _zip([], {f"originals/{i}.txt": b"x" for i in range(3)})

    with pytest.raises(BackupImportError, match="more than 3 entries"):
        _restore(upload, Recorder())


def test_names_that_would_land_elsewhere_are_rejected_not_written() -> None:
    # A name with folders ("nested/b.txt") is a valid stored name since pass 18 (it
    # stays inside the originals store); "../" and control characters never are.
    documents = [
        _document("../evil.txt"),
        _document("nested/b.txt"),
        _document("bad\x00name.txt"),
        _document("ok.txt"),
        {"filename": 42},
    ]
    members = {
        "originals/../evil.txt": b"evil",
        "originals/nested/b.txt": b"b",
        "originals/ok.txt": b"fine",
    }
    recorder = Recorder()

    outcome = _restore(_zip(documents, members), recorder)

    assert recorder.queued == [("nested/b.txt", b"b"), ("ok.txt", b"fine")]
    assert set(outcome.rejected) == {"../evil.txt", "bad\x00name.txt"}


def test_a_damaged_or_oversized_original_is_rejected_and_the_rest_restored() -> None:
    upload = _zip(
        [_document("broken.txt"), _document("huge.txt"), _document("ok.txt")],
        {
            "originals/broken.txt": b"A" * 4096,
            "originals/huge.txt": b"B" * 200,
            "originals/ok.txt": b"fine",
        },
    )
    data = bytearray(upload.getvalue())
    # Corrupt broken.txt's compressed bytes (its CRC no longer matches).
    with zipfile.ZipFile(io.BytesIO(bytes(data))) as archive:
        info = archive.getinfo("originals/broken.txt")
    start = info.header_offset + 30 + len(info.filename.encode()) + len(info.extra)
    data[start + 2] ^= 0xFF
    recorder = Recorder()

    outcome = _restore(io.BytesIO(bytes(data)), recorder, max_bytes=100)

    assert recorder.queued == [("ok.txt", b"fine")]
    assert set(outcome.rejected) == {"broken.txt", "huge.txt"}


class FeedbackSink:
    def __init__(self) -> None:
        self.rows: list[Feedback] = []

    def import_rows(self, rows: list[Feedback], workspace: str) -> int:
        self.rows.extend(rows)
        return len(rows)


def _feedback_line(index: int) -> str:
    return (
        json.dumps(
            {
                "id": f"row-{index}",
                "question": f"Question {index}?",
                "rating": "up",
                "created_at": 1_700_000_000.0 + index,
            }
        )
        + "\n"
    )


def test_feedback_past_the_byte_cap_stops_and_keeps_the_rows_before_it(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    lines = [_feedback_line(index) for index in range(10)]
    monkeypatch.setattr(restore, "_FEEDBACK_MAX_BYTES", len(lines[0]) * 3 + 1)
    sink = FeedbackSink()

    outcome = _restore(
        _zip([], {"feedback.jsonl": "".join(lines).encode()}),
        Recorder(),
        feedback_store=sink,
    )

    assert [row.id for row in sink.rows] == ["row-0", "row-1", "row-2"]
    assert outcome.feedback_imported == 3


def test_a_name_listed_twice_in_the_manifest_is_queued_once() -> None:
    recorder = Recorder()

    outcome = _restore(
        _zip([_document("a.txt"), _document("a.txt")], {"originals/a.txt": b"alpha"}), recorder
    )

    assert recorder.queued == [("a.txt", b"alpha")]
    assert outcome.skipped == ["a.txt"]


def test_a_fetched_document_keeps_where_it_came_from() -> None:
    documents = [
        {
            **_document("page.html"),
            "source_url": "https://example.com/page",
            "source_etag": '"v1"',
            "source_last_modified": "Mon, 01 Jan 2024 00:00:00 GMT",
            "source_refresh_minutes": 30,
        },
        # Not a URL the server could have fetched, and an older manifest's row.
        {**_document("odd.html"), "source_url": "file:///etc/passwd"},
        _document("plain.txt"),
        # A validator no request could carry (non-ASCII): the URL is kept, it isn't.
        {
            **_document("latin.html"),
            "source_url": "https://example.com/latin",
            "source_etag": '"caf\xe9"',
            # Not a number of minutes the API takes: left out.
            "source_refresh_minutes": -5,
        },
    ]
    upload = _zip(
        documents,
        {
            "originals/page.html": b"<p>a</p>",
            "originals/odd.html": b"<p>b</p>",
            "originals/plain.txt": b"c",
            "originals/latin.html": b"<p>d</p>",
        },
    )
    recorder = Recorder()
    _restore(upload, recorder)
    assert recorder.sources == {
        "page.html": DocumentSource(
            "https://example.com/page", '"v1"', "Mon, 01 Jan 2024 00:00:00 GMT", 30
        ),
        "odd.html": None,
        "plain.txt": None,
        "latin.html": DocumentSource("https://example.com/latin"),
    }


def test_the_manifest_writes_a_fetched_documents_source_and_refresh_interval() -> None:
    from api.export import _source_fields
    from api.repository import DocumentMetadata

    meta = DocumentMetadata(
        chunk_count=1,
        page_count=1,
        byte_size=1,
        uploaded_at=1.0,
        chunker_version=9,
        source_url="https://example.com/page",
        source_etag='"v1"',
        source_refresh_minutes=0,
    )
    assert _source_fields(meta) == {
        "source_url": "https://example.com/page",
        "source_etag": '"v1"',
        "source_refresh_minutes": 0,
    }
    assert _source_fields(DocumentMetadata(1, 1, 1, 1.0, 9)) == {}


def test_json_nested_past_the_parsers_depth_is_a_bad_row_or_manifest_not_a_500() -> None:
    deep = "[" * 100_000 + "]" * 100_000
    lines = [_feedback_line(0), deep + "\n", _feedback_line(1)]
    sink = FeedbackSink()

    outcome = _restore(
        _zip([], {"feedback.jsonl": "".join(lines).encode()}), Recorder(), feedback_store=sink
    )

    # The rows on both sides of the nested line are kept; nothing is listed as damaged.
    assert [row.id for row in sink.rows] == ["row-0", "row-1"]
    assert outcome.rejected == []

    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        archive.writestr("manifest.json", deep)
    buffer.seek(0)
    with pytest.raises(restore.BackupImportError, match="not a DocRAG backup manifest"):
        _restore(buffer, Recorder())


def test_importing_while_a_document_is_being_indexed_skips_it(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import io
    import json
    import zipfile

    from api.ingestion import ingest_sequencer

    manifest = {
        "manifest_version": 1,
        "documents": [{"filename": "a.txt", "original": "originals/a.txt"}],
    }
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        archive.writestr("manifest.json", json.dumps(manifest))
        archive.writestr("originals/a.txt", b"Intro\nalpha")
    clear_dependency_caches()
    settings = make_settings()
    with TestClient(hermetic_app(settings, QdrantClient(":memory:"))) as client:
        sequence = ingest_sequencer.admit("a.txt")  # a first import's job, still running
        try:
            response = client.post(
                "/import", files={"file": ("b.zip", buffer.getvalue(), "application/zip")}
            )
        finally:
            ingest_sequencer.release("a.txt")
        assert response.is_success, response.text
        assert response.json()["jobs"] == [] and response.json()["skipped"] == ["a.txt"]
        assert sequence is not None
    clear_dependency_caches()


def test_a_restored_document_keeps_its_watched_folder_only_when_its_file_is_there(
    tmp_path: object,
) -> None:
    from pathlib import Path

    from api.restore import _watched_from

    folder = Path(str(tmp_path))
    (folder / "here.txt").write_text("x")
    assert _watched_from({"watched_from": str(folder)}, "here.txt") == str(folder)
    assert _watched_from({"watched_from": str(folder)}, "elsewhere.txt") is None
    assert _watched_from({"watched_from": "relative/path"}, "here.txt") is None


def test_a_backup_this_server_wrote_restores_past_the_upload_entry_cap(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import api.restore as restore

    monkeypatch.setattr(restore, "MAX_MEMBERS", 3)
    backup = backup_zip([f"d{i}.txt" for i in range(6)])

    uploaded = restore.verify_backup(io.BytesIO(backup), 1 << 20)
    assert not uploaded.ok and "more than 3 entries" in uploaded.problems[0]
    stored = restore.verify_backup(io.BytesIO(backup), 1 << 20, stored=True)
    assert stored.ok and stored.documents == 6 and stored.would_restore == 6

    queued: list[str] = []

    def enqueue(name: str, *args: object, **kwargs: object) -> object:
        queued.append(name)
        return {"job_id": name}

    with pytest.raises(restore.BackupImportError):
        restore.restore_backup(
            io.BytesIO(backup),
            existing_filenames=set(),
            max_original_bytes=1 << 20,
            has_room=lambda size: True,
            enqueue=enqueue,  # type: ignore[arg-type]
            feedback_store=None,
        )
    restore.restore_backup(
        io.BytesIO(backup),
        existing_filenames=set(),
        max_original_bytes=1 << 20,
        has_room=lambda size: True,
        enqueue=enqueue,  # type: ignore[arg-type]
        feedback_store=None,
        stored=True,
    )
    assert len(queued) == 6


def test_a_cancelled_restore_queues_nothing_more_and_leaves_the_feedback() -> None:
    import api.restore as restore

    queued: list[str] = []

    def enqueue(name: str, *args: object, **kwargs: object) -> object:
        queued.append(name)
        return {"job_id": name}

    outcome = restore.restore_backup(
        io.BytesIO(backup_zip(["a.txt", "b.txt", "c.txt"])),
        existing_filenames=set(),
        max_original_bytes=1 << 20,
        has_room=lambda size: True,
        enqueue=enqueue,  # type: ignore[arg-type]
        feedback_store=None,
        stop=lambda: len(queued) >= 1,
    )
    assert queued == ["a.txt"] and outcome.deferred == []


def test_a_background_restore_the_index_refuses_leaves_no_spooled_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from fastapi import HTTPException

    import api.imports as imports

    monkeypatch.setattr(imports.tempfile, "tempdir", str(tmp_path))
    clear_dependency_caches()
    app = hermetic_app(make_settings(), QdrantClient(":memory:"))

    def refuse(self: object, settings: object, **kwargs: object) -> None:
        raise HTTPException(status_code=409, detail="built for another embedding setup")

    with TestClient(app) as client:
        monkeypatch.setattr("api.repository.VectorRepository.ensure_writable", refuse)
        refused = client.post(
            "/import",
            files={"file": ("backup.zip", backup_zip(["a.txt"]), "application/zip")},
            data={"background": "true"},
        )
        assert refused.status_code == 409
    assert list(tmp_path.glob("docrag-restore-*")) == []
    clear_dependency_caches()


class _Each(StaticEmbeddingProvider):
    def embed_texts(self, texts: Sequence[str]) -> list[Any]:
        return [make_embedding(1.0) for _ in texts]


def test_a_restore_never_overwrites_a_document_indexed_while_it_waited() -> None:
    from api.ingestion import IngestionError
    from api.pipeline import IngestService
    from api.routes.backup import _restore

    settings = pipeline_settings()
    repository = VectorRepository(QdrantClient(":memory:"))
    queued: dict[str, Any] = {}

    def enqueue(**kwargs: Any) -> Any:
        queued[kwargs["filename"]] = kwargs
        from api.schemas import DocumentJobAcceptedResponse

        return DocumentJobAcceptedResponse(
            job_id=kwargs["filename"], filename=kwargs["filename"], state="queued"
        )

    queue = SimpleNamespace(enqueue=enqueue, backlog=SimpleNamespace(has_room=lambda size: True))
    _restore(io.BytesIO(backup_zip(["a.txt"])), repository, settings, queue, None, None)  # type: ignore[arg-type]
    precondition = queued["a.txt"]["precondition"]
    precondition()  # still absent: the restore goes ahead
    IngestService(repository, _Each([]), settings).ingest("a.txt", b"Intro\nnewer upload")
    with pytest.raises(IngestionError, match="newer document was kept"):
        precondition()


def test_a_document_uploaded_while_a_background_restore_waits_is_kept(
    tmp_path: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    import threading

    from tests.helpers.servers import running_server
    from tests.routes_http.support import upload_and_wait, wait_until

    room = threading.Event()
    waiting = threading.Event()

    def held_until_released(has_room: Any, size: int, status: Any) -> bool:
        waiting.set()
        return room.wait(10)

    with running_server(monkeypatch, raw_document_dir=str(tmp_path / "raw")) as client:
        monkeypatch.setattr("api.import_feed.wait_for_room", held_until_released)
        started = client.post(
            "/import",
            data={"background": "true"},
            files={"file": ("b.zip", backup_zip(["a.txt"]))},
        )
        assert started.status_code in (200, 202), started.text
        assert waiting.wait(10)
        # Uploaded while the restore waits for room: newer than the backup's copy.
        upload_and_wait(client, "a.txt", b"Intro\nthe newer upload")
        room.set()
        import_id = started.json()["import_id"]
        wait_until(lambda: client.get(f"/documents/imports/{import_id}").json()["finished_at"])

        def failed_jobs() -> list[Any]:
            return client.get("/documents/jobs", params={"state": "failed"}).json().get("jobs", [])

        wait_until(lambda: any(j["filename"] == "a.txt" for j in failed_jobs()))
        text = " ".join(c["text"] for c in client.get("/documents/a.txt/content").json()["chunks"])
        assert "newer upload" in text


Admin = tuple[TestClient, ScheduledBackup, Clock, Path]


def test_a_backup_restores_only_the_documents_asked_for(admin: Admin) -> None:  # noqa: F811
    client, backup, _, _ = admin
    for name in ("a.txt", "b.txt"):
        assert upload_and_wait(client, name, f"Intro\n{name} body".encode())["state"] == "done"
    (written,) = backup.run_once()
    for name in ("a.txt", "b.txt"):
        assert client.delete(f"/documents/{name}").status_code == 200

    restored = client.post(
        f"/backups/{written.name}/restore", params={"only": ["b.txt", "zzz.txt"]}
    ).json()
    (job,) = restored["jobs"]
    assert job["filename"] == "b.txt"
    assert "zzz.txt (not in this backup)" in restored["rejected"]
    assert wait_for_job(client, job["job_id"])["state"] == "done"
    assert client.get("/documents").json()["filenames"] == ["b.txt"]


def test_restore_says_which_names_it_didnt_restore_and_fails() -> None:
    import argparse
    import io

    from cli.admin_commands import cmd_backup

    class _Client:
        def restore_stored_backup(self, name: str, only: Any = None, **_: Any) -> dict[str, Any]:
            return {
                "jobs": [],
                "skipped": [],
                "deferred": [],
                "rejected": ["typo.pdf (not in this backup)"],
            }

    out = io.StringIO()
    args = argparse.Namespace(action="restore", target="b.zip", only=["typo.pdf"], json=False)
    assert cmd_backup(_Client(), args, out) == 1  # type: ignore[arg-type]
    assert "not restored: typo.pdf (not in this backup)" in out.getvalue()


def test_a_restore_dry_run_lists_what_it_would_do_and_changes_nothing(admin: Any) -> None:  # noqa: F811
    from tests.routes_http.support import upload_and_wait

    client, backup, _, _ = admin
    for name in ("a.txt", "b.txt"):
        assert upload_and_wait(client, name, f"Intro\n{name} body".encode())["state"] == "done"
    (written,) = backup.run_once()
    assert client.delete("/documents/a.txt").status_code == 200
    dry = client.post(f"/backups/{written.name}/restore", params={"dry_run": "true"}).json()
    assert dry["dry_run"] is True and dry["jobs"] == []
    assert dry["would_restore"] == ["a.txt"] and dry["skipped"] == ["b.txt"]
    assert client.get("/documents").json()["filenames"] == ["b.txt"]


def test_a_dry_run_rejects_the_name_a_restore_would(tmp_path: Path) -> None:
    import json
    import zipfile
    from types import SimpleNamespace

    import api.routes.backup as backup_routes
    from api.raw_documents import RawDocumentStore
    from tests.factories import make_test_settings

    backup = io.BytesIO()
    with zipfile.ZipFile(backup, "w") as archive:
        documents = [
            {"filename": name, "original": f"originals/{name}"} for name in ("A.txt", "new.txt")
        ]
        archive.writestr(
            "manifest.json", json.dumps({"manifest_version": 1, "documents": documents})
        )
        for name in ("A.txt", "new.txt"):
            archive.writestr(f"originals/{name}", b"Intro\nalpha")
    repository: Any = SimpleNamespace(filename_metadata=lambda settings: {"a.txt": None})
    report = backup_routes._restore(
        backup,
        repository,
        make_test_settings(),
        None,  # type: ignore[arg-type]
        RawDocumentStore(tmp_path),
        None,
        dry_run=True,
    )
    assert report.rejected == ["A.txt"] and report.would_restore == ["new.txt"]
    assert not backup_routes._verify_running.locked()
