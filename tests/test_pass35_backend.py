"""Pass 35: backend fixes (Continue's owner, settings merge, sitemap shutdown, mbox, ...)."""

from __future__ import annotations

import time
from types import SimpleNamespace
from typing import Any

import pytest

from tests.factories import make_test_settings


def _trace(key_name: str) -> Any:
    from api.tracing import QueryTrace

    return QueryTrace(
        trace_id="t1",
        created_at=0.0,
        question="q",
        mode="stream",
        status="ok",
        config=None,
        candidates=[],
        prompt_messages=[{"role": "user", "content": "q"}],
        answer="cut",
        cited_source_numbers=[],
        timings=None,
        error=None,
        truncated=True,
        key_name=key_name,
    )


def test_another_keys_answer_cannot_be_continued() -> None:
    from api.answer_stream import StreamingAnswers
    from api.continuation import ContinueRefused

    holder = SimpleNamespace(_trace_store=object())
    settings = make_test_settings()
    with pytest.raises(ContinueRefused) as refused:
        StreamingAnswers.continuable(holder, "t1", _trace("alice"), settings, "bob")  # type: ignore[arg-type]
    assert refused.value.status_code == 404


def test_workspace_settings_update_merges_in_one_step() -> None:
    from api.workspace_settings import WorkspaceSettingsStore

    store = WorkspaceSettingsStore()
    store.put("w", {"answer_language": "fr"})
    merged = {"answer_language": "fr", "rerank_min_score": 0.3}
    assert store.update("w", rerank_min_score=0.3) == merged
    assert store.get("w") == merged


def test_shutdown_finishes_imports_still_queued(monkeypatch: pytest.MonkeyPatch) -> None:
    from api import sitemap

    monkeypatch.setattr(sitemap, "_pending", {"c": 2})
    queued = sitemap.ImportStatus("q", "u", "", 3, time.time(), collection="c")
    running = sitemap.ImportStatus("r", "u", "", 3, time.time(), begun=True, collection="c")
    monkeypatch.setattr(sitemap, "_imports", {"q": queued, "r": running})
    monkeypatch.setattr(sitemap, "_pool", None)
    try:
        sitemap.shutdown_imports()
        assert queued.finished_at is not None and queued.cancelled_pages == 3
        assert running.finished_at is None and running.cancel.is_set()
        assert sitemap._pending == {"c": 1}
    finally:
        sitemap.reopen_imports()


def test_an_unescaped_from_line_in_a_body_does_not_split_the_message() -> None:
    from api.parsers.mbox import parse_mbox_document

    content = (
        b"From a@example.com Mon Jan  1 00:00:00 2024\n"
        b"Subject: one\n\nFirst line.\nFrom here on, the body goes on.\n\n"
        b"From b@example.com Mon Jan  1 00:00:00 2024\n"
        b"Subject: two\n\nSecond message.\n"
    )
    pages = {section.page for section in parse_mbox_document("box.mbox", content)}
    assert pages == {1, 2}
    crlf = content.replace(b"\n", b"\r\n")
    assert {s.page for s in parse_mbox_document("box.mbox", crlf)} == {1, 2}


def test_two_backups_in_one_second_both_survive(
    tmp_path: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    import api.scheduled_backup as module

    class _Stream(list[bytes]):
        originals_missing = 0

        def close(self) -> None:
            pass

    class _Written(Exception):
        pass

    def stop(*_: Any, **__: Any) -> None:
        raise _Written  # the backup is in place: the rest of the run isn't the test's

    monkeypatch.setattr(module, "build_export", lambda *a, **k: _Stream([b"zip"]))
    monkeypatch.setattr(module, "low_on_space", lambda *a: None)
    monkeypatch.setattr(module, "audit", lambda *a, **k: None)
    monkeypatch.setattr(module, "verify_backup", stop)
    holder = SimpleNamespace(
        _clock=lambda: 1_700_000_000.0,
        _repository=SimpleNamespace(forget_listing=lambda settings: None),
        _feedback_store=None,
        _own_settings=None,
    )
    target = SimpleNamespace(settings=make_test_settings(), raw_store=None)
    for _ in range(2):
        with pytest.raises(_Written):
            module.ScheduledBackup._write(holder, target, tmp_path, "w")  # type: ignore[arg-type]
    names = sorted(path.name for path in tmp_path.glob("docrag-*.zip"))
    assert len(set(names)) == 2 and all((tmp_path / name).exists() for name in names)
    assert all(module.BACKUP_NAME_RE.fullmatch(name) for name in names)


def test_a_watched_file_deleted_while_waiting_for_its_retry_is_forgotten() -> None:
    from api.watch import FolderWatcher

    holder = SimpleNamespace(_sent={}, _gave_up={}, _retry={"gone.txt": object()}, _seen=set())
    FolderWatcher._forget_gone(holder, [])  # type: ignore[arg-type]
    assert holder._retry == {}


def test_a_failing_answer_check_is_one_questions_error_in_a_sync_batch(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from api.dependencies import clear_dependency_caches
    from tests.routes_http.support import upload_and_wait
    from tests.test_pass21_features import _DOC, _client

    calls = {"n": 0}
    import api.routes.questions as questions

    real = questions.answered_response

    def flaky(*args: Any, **kwargs: Any) -> Any:
        calls["n"] += 1
        if calls["n"] == 1:
            raise RuntimeError("Qdrant went away")
        return real(*args, **kwargs)

    monkeypatch.setattr(questions, "answered_response", flaky)
    with _client("Staff take annual leave of 28 days [1].") as client:
        assert upload_and_wait(client, "leave.txt", _DOC)["state"] == "done"
        response = client.post("/questions/batch", json={"questions": ["leave?", "again?"]})
        assert response.status_code == 200
        first, second = response.json()["answers"]
        assert first["error"] and first.get("answer") is None
        assert second["answer"]["answer"]
    clear_dependency_caches()


def test_a_background_batch_refused_for_its_rate_is_not_left_running(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from fastapi import HTTPException

    import api.routes.questions as questions
    from api.batch_jobs import BatchJobStore
    from api.dependencies import clear_dependency_caches
    from tests.test_pass21_features import _client

    store = BatchJobStore()
    monkeypatch.setattr(questions, "batch_job_store", lambda: store)

    def refuse(*_: Any) -> None:
        raise HTTPException(status_code=429, detail="Too many requests")

    monkeypatch.setattr(questions, "charge_batch", refuse)
    with _client("x") as client:
        response = client.post("/questions/batch/jobs", json={"questions": ["a?", "b?"]})
        assert response.status_code == 429
        assert not store._jobs
    clear_dependency_caches()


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


def test_what_if_rows_are_chosen_in_the_archive(tmp_path: Any) -> None:
    from dataclasses import replace

    from api.trace_archive import TraceArchive

    archive = TraceArchive(str(tmp_path / "t.db"), 100)
    base = replace(_trace(""), answer_status="answered", truncated=False)
    archive.add(replace(base, trace_id="ok", created_at=1.0))
    archive.add(replace(base, trace_id="summary", kind="summary", created_at=2.0))
    archive.add(replace(base, trace_id="spanned", spans=["a", "b"], created_at=3.0))
    archive.add(replace(base, trace_id="nostatus", answer_status=None, created_at=4.0))
    rows = archive.summaries(None, 10, None, replayable=True)
    assert [row.trace_id for row in rows] == ["ok"]


def test_the_sqlite_job_store_keeps_its_cap_without_counting_each_insert(tmp_path: Any) -> None:
    from api.jobs import SqliteIngestJobStore

    store = SqliteIngestJobStore(str(tmp_path / "jobs.db"), 3)
    ids = []
    for index in range(6):
        job = store.create(f"f{index}.md")
        store.update(job.id, state="done")
        ids.append(job.id)
    kept = [job_id for job_id in ids if store.get(job_id) is not None]
    assert kept == ids[-3:] and store._rows == 3


def test_a_summary_reads_its_passages_without_counting_them_again() -> None:
    from api.summarize import DocumentSummarizer

    counted: list[str] = []
    repository = SimpleNamespace(
        chunks_for_filename=lambda settings, filename, narrow=None, *, limit=None: [
            {"text": "Alpha.", "filename": "a.md", "chunk_id": "c1", "page": 1}
        ],
        chunk_count_for_filename=lambda *a, **k: counted.append("count") or 1,
    )
    holder = SimpleNamespace(_repository=repository, _checked_count=lambda *a: counted.append("x"))
    chunks = DocumentSummarizer._document_chunks(holder, make_test_settings(), "a.md")  # type: ignore[arg-type]
    assert len(chunks) == 1 and counted == []
