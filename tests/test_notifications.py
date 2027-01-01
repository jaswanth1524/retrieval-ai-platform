"""Failure notifications (NOTIFY_URL): what is sent, to whom, and what is never in it."""

from __future__ import annotations

import threading
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from qdrant_client import QdrantClient

from api import notify as notify_module
from api.dependencies import clear_dependency_caches
from api.keys import key_table
from api.notify import Notifier, NotifyError, chosen_events, notify, set_notifier
from tests.factories import make_test_settings
from tests.helpers.notifications import Webhook, notifier_for
from tests.routes_http.support import hermetic_app, keyed_client, make_settings
from tests.test_pipeline import make_settings as pipeline_settings


def test_an_event_is_posted_once_per_interval_and_repeats_are_counted() -> None:
    webhook, clock = Webhook(), [100.0]
    notifier = notifier_for(webhook, clock)
    try:
        assert notifier.notify("backup_failed", "first") is True
        assert webhook.arrived.wait(5)
        assert notifier.notify("backup_failed", "second") is False
        assert notifier.notify("backup_failed", "third") is False
        # Another event has its own clock.
        assert notifier.notify("watch_gave_up", "a file") is True
        clock[0] += 3601
        webhook.arrived.clear()
        assert notifier.notify("backup_failed", "fourth") is True
        assert webhook.arrived.wait(5)
    finally:
        notifier.close()
    texts = [call["json"]["text"] for call in webhook.calls]
    assert texts[0] == "DocRAG: backup failed\nfirst"
    assert texts[-1].endswith("fourth (2 more like it since the last notice.)")
    assert all(call["follow_redirects"] is False for call in webhook.calls)


def test_only_chosen_events_are_sent_and_an_unknown_name_is_refused() -> None:
    webhook = Webhook()
    notifier = notifier_for(webhook, [0.0], notify_events="backup_failed, watch_gave_up")
    try:
        assert notifier.notify("reindex_failed", "x") is False
    finally:
        notifier.close()
    assert webhook.calls == []
    assert "config_warning" in chosen_events("")
    with pytest.raises(ValueError, match="unknown events: backups"):
        chosen_events("backups")


def test_ntfy_gets_plain_text_and_a_failure_never_names_the_secret_path() -> None:
    webhook = Webhook(status=500)
    notifier = notifier_for(webhook, [0.0], notify_format="text")
    try:
        with pytest.raises(NotifyError) as failure:
            notifier.send("test", "hello")
    finally:
        notifier.close()
    assert webhook.calls[0]["content"] == b"hello"
    assert webhook.calls[0]["headers"]["Title"] == "DocRAG: test"
    assert str(failure.value) == "hooks.example.com answered 500"


def test_a_private_webhook_address_is_refused_unless_allowed() -> None:
    webhook = Webhook()
    private = make_test_settings(notify_url="http://127.0.0.1:9/hook")
    refused = Notifier(private, post=webhook)
    allowed = Notifier(private.model_copy(update={"notify_allow_private": True}), post=webhook)
    try:
        with pytest.raises(NotifyError, match="NOTIFY_ALLOW_PRIVATE"):
            refused.send("test", "x")
        assert webhook.calls == []
        allowed.send("test", "x")
        assert len(webhook.calls) == 1
    finally:
        refused.close()
        allowed.close()


def test_notify_without_a_notifier_does_nothing_and_never_raises() -> None:
    set_notifier(None)
    notify("backup_failed", "nobody is listening")

    class Broken:
        def notify(self, event: str, text: str) -> bool:
            raise RuntimeError("boom")

        def close(self) -> None:
            pass

    notify_module._notifier = Broken()  # type: ignore[assignment]
    try:
        notify("backup_failed", "still fine")
    finally:
        notify_module._notifier = None


def test_a_failed_backup_and_a_file_the_watcher_gave_up_on_are_reported(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from api.scheduled_backup import BackupStatus, ScheduledBackup

    sent: list[tuple[str, str]] = []
    monkeypatch.setattr(
        "api.scheduled_backup.notify", lambda event, text: sent.append((event, text))
    )
    backup = ScheduledBackup(
        make_test_settings(backup_dir=str(tmp_path)),
        repository=None,  # type: ignore[arg-type]
        targets=lambda: [],
        feedback_store=None,
        export_lock=threading.Lock(),
    )
    backup._note(BackupStatus(1.0, "default", True))
    backup._note(BackupStatus(2.0, "legal", False, error="disk full"))
    assert sent == [
        ("backup_failed", "The scheduled backup of workspace 'legal' failed: see the server log")
    ]


def test_the_test_route_sends_now_and_says_how_it_went(monkeypatch: pytest.MonkeyPatch) -> None:
    clear_dependency_caches()
    settings = make_settings()
    monkeypatch.setattr("api.main.get_app_settings", lambda: settings)
    monkeypatch.setattr("api.dependencies.get_app_settings", lambda: settings)
    webhook = Webhook()
    try:
        with TestClient(hermetic_app(settings, QdrantClient(":memory:"))) as client:
            assert client.post("/admin/notify-test").status_code == 404
            set_notifier(notifier_for(webhook, [0.0]))
            assert client.post("/admin/notify-test").json() == {"sent": True, "error": None}
            webhook.status = 403
            assert client.post("/admin/notify-test").json() == {
                "sent": False,
                "error": "hooks.example.com answered 403",
            }
    finally:
        set_notifier(None)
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


def test_a_workspace_limited_key_cannot_send_a_test_notification(tmp_path: Path) -> None:
    keys = tmp_path / "keys.toml"
    keys.write_text(key_table("carol", "carol-key", "full", ["legal"]))
    with keyed_client("shared", api_keys_file=str(keys), workspaces_enabled=True) as client:
        refused = client.post("/admin/notify-test", headers={"X-API-Key": "carol-key"})
        assert refused.status_code == 403
        # A key with every workspace gets as far as "notifications are off".
        allowed = client.post("/admin/notify-test", headers={"X-API-Key": "shared"})
        assert allowed.status_code == 404


def test_a_failed_upload_is_notified_but_not_the_watchers(monkeypatch: pytest.MonkeyPatch) -> None:
    import api.ingest_jobs as ingest_jobs
    from api.ingest_jobs import IngestRequest, _report_failure
    from tests.factories import make_test_settings

    sent: list[tuple[str, str]] = []
    monkeypatch.setattr(ingest_jobs, "notify", lambda event, text: sent.append((event, text)))
    settings = make_test_settings()
    _report_failure(IngestRequest("a.pdf", b"", kind="upload"), settings, "it is encrypted")
    _report_failure(IngestRequest("b.pdf", b"", kind="watch"), settings, "x")
    _report_failure(IngestRequest("c.pdf", b"", kind="reindex"), settings, "x")
    assert [event for event, _ in sent] == ["ingest_failed"]
    assert "'a.pdf' (upload, workspace 'default') failed: it is encrypted" in sent[0][1]


def test_a_finished_batch_is_notified(monkeypatch: pytest.MonkeyPatch) -> None:
    import api.batch_jobs as batch_jobs
    from api.batch_jobs import BatchJob, run_batch_job

    sent: list[tuple[str, str]] = []
    monkeypatch.setattr(batch_jobs, "notify", lambda event, text: sent.append((event, text)))

    class Failed:
        error = "no slot"

    def answer(question: str, stop: Any) -> Any:
        if question == "bad?":
            raise RuntimeError("model down")
        return object()

    job = BatchJob("b1", "c", ["good?", "bad?"])
    run_batch_job(job, lambda: lambda: None, answer, lambda q, exc: Failed())
    assert job.state == "done"
    assert sent == [("batch_finished", "A batch of 2 questions done: 2 asked, 1 failed.")]


def test_refusals_and_refreshes_are_not_reported_as_failed_ingests(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from types import SimpleNamespace

    import api.ingest_jobs as ingest_jobs
    from api.ingest_jobs import IngestRequest, run_ingest_job
    from api.ingestion import IngestionError, IngestRefusedError
    from api.jobs import IngestJobStore
    from tests.factories import make_test_settings

    sent: list[str] = []
    monkeypatch.setattr(ingest_jobs, "notify", lambda event, text: sent.append(event))
    settings = make_test_settings()

    def failing(exc: Exception) -> Any:
        def ingest(*args: Any, **kwargs: Any) -> Any:
            raise exc

        return SimpleNamespace(settings=settings, ingest=ingest)

    store = IngestJobStore(max_retained=10)
    for exc, request in (
        (IngestRefusedError("a newer version was kept"), IngestRequest("a.txt", b"x")),
        (
            IngestionError("disk full"),
            IngestRequest("b.txt", b"x", kind="url", report_failure=False),
        ),
        (IngestionError("disk full"), IngestRequest("c.txt", b"x")),
    ):
        job = store.create(request.filename, "")
        run_ingest_job(store, job.id, failing(exc), request)  # type: ignore[arg-type]
        assert store.get(job.id).state == "failed"  # type: ignore[union-attr]
    assert sent == ["ingest_failed"]


def test_a_webhook_goes_to_the_address_checked_not_a_second_lookup() -> None:
    import http.server
    import threading

    from api.notify import _pinned_post

    seen: list[tuple[str, bytes]] = []

    class _Hook(http.server.BaseHTTPRequestHandler):
        def do_POST(self) -> None:  # noqa: N802 - http.server's name
            body = self.rfile.read(int(self.headers["Content-Length"]))
            seen.append((self.headers["Host"], body))
            self.send_response(204)
            self.end_headers()

        def log_message(self, *args: Any) -> None:
            pass

    server = http.server.HTTPServer(("127.0.0.1", 0), _Hook)
    port = server.server_address[1]
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        # A name that resolves nowhere: only the pinned address can reach the server.
        response = _pinned_post(
            f"http://hooks.invalid:{port}/T0/secret", address="127.0.0.1", json={"text": "hi"}
        )
    finally:
        server.shutdown()
    assert response.status_code == 204
    assert seen == [(f"hooks.invalid:{port}", b'{"text":"hi"}')]


def test_the_notifier_pins_its_default_post_to_the_checked_address(monkeypatch: Any) -> None:
    from api import notify

    sent: list[dict[str, Any]] = []
    monkeypatch.setattr(
        notify,
        "_pinned_post",
        lambda url, address, **kw: (
            sent.append({"url": url, "address": address}) or httpx_response()
        ),
    )
    notifier = notify.Notifier(
        pipeline_settings(notify_url="https://hooks.example.com/T0"),
        check_address=lambda url: ["93.184.216.34"],
    )
    try:
        notifier.send("backup_failed", "x")
    finally:
        notifier.close()
    assert sent == [{"url": "https://hooks.example.com/T0", "address": "93.184.216.34"}]


def httpx_response() -> Any:
    import httpx

    return httpx.Response(200, request=httpx.Request("POST", "https://hooks.example.com"))


def test_a_bad_webhook_url_is_a_notify_error_and_unreachable_addresses_fall_through(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import httpx

    import api.notify as notify

    bad = notify.Notifier(
        make_test_settings(notify_url="https://hooks.example:99999/x"), check_address=lambda _: []
    )
    with pytest.raises(notify.NotifyError, match="not a usable URL"):
        bad.send("test", "hi")

    tried: list[str] = []

    def pinned(url: str, address: str, **_: Any) -> httpx.Response:
        tried.append(address)
        if ":" in address:
            raise httpx.ConnectError("no route")
        return httpx.Response(200)

    monkeypatch.setattr(notify, "_pinned_post", pinned)
    good = notify.Notifier(
        make_test_settings(notify_url="https://hooks.example/x"),
        check_address=lambda _: ["2001:db8::1", "93.184.216.34"],
    )
    good.send("test", "hi")
    assert tried == ["2001:db8::1", "93.184.216.34"]


def test_the_webhook_never_carries_the_copy_commands_output() -> None:
    from api.scheduled_backup import _webhook_reason

    said = "the copy command failed (exit 1): s3://bucket/x?X-Amz-Signature=secret"
    assert "secret" not in _webhook_reason(said)
    assert _webhook_reason(said).startswith("the copy command failed (exit 1)")
    assert _webhook_reason("/srv/backups/legal: Permission denied") == "see the server log"


def test_a_notice_that_never_went_out_does_not_hold_back_the_next() -> None:
    webhook, clock = Webhook(status=500), [100.0]
    notifier = notifier_for(webhook, clock)
    try:
        assert notifier.notify("backup_failed", "first") is True
        notifier._pool.submit(lambda: None).result(5)  # the first has been tried
        webhook.status = 200
        clock[0] += 60
        assert notifier.notify("backup_failed", "second") is True
        notifier._pool.submit(lambda: None).result(5)
        clock[0] += 60
        assert notifier.notify("backup_failed", "third") is False  # one did go out now
    finally:
        notifier.close()
