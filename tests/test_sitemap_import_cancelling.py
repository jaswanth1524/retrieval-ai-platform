"""Sitemap imports stopped while queued, waiting for room or at shutdown."""

from __future__ import annotations

import threading
import time
from types import SimpleNamespace
from typing import Any

import pytest
from fastapi import HTTPException

from tests.factories import make_test_settings


def test_sitemap_imports_waiting_past_the_limit_are_refused(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from api import sitemap
    from api.storage import require_import_room

    waiting = [sitemap.ImportStatus(str(n), "u", "", 3, time.time()) for n in range(3)]
    monkeypatch.setattr(sitemap, "_imports", {s.id: s for s in waiting})
    settings = make_test_settings(max_waiting_imports=3)
    with pytest.raises(HTTPException) as refused:
        require_import_room(settings, sitemap=True)
    assert refused.value.status_code == 429
    waiting[0].begun = True
    require_import_room(settings, sitemap=True)
    require_import_room(make_test_settings(max_waiting_imports=0), sitemap=True)


def test_a_sitemap_waiting_for_room_stops_as_soon_as_it_is_cancelled() -> None:
    from api import sitemap
    from api.url_fetch import BacklogFullError

    def fetch(*_: object) -> Any:
        raise BacklogFullError("full")

    job = SimpleNamespace(
        queue=SimpleNamespace(
            ingest_service=SimpleNamespace(settings=make_test_settings()),
            backlog=SimpleNamespace(has_room=lambda size: False),
        ),
        indexed={},
        lastmods={},
        fetch=fetch,
    )
    status = sitemap.ImportStatus("i", "u", "", 2, time.time())
    threading.Timer(0.2, status.cancel.set).start()
    started = time.monotonic()
    sitemap._import_pages(["https://a/1", "https://a/2"], job, status=status)  # type: ignore[arg-type]
    assert time.monotonic() - started < 3
    assert status.cancelled_pages == 2


def test_a_sitemap_import_cancelled_while_queued_ends_at_once(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from api import sitemap

    monkeypatch.setattr(sitemap, "_pending", {"c": 2})
    queued = sitemap.ImportStatus("q", "u", "", 4, time.time(), collection="c")
    sitemap.cancel_import(queued)
    assert queued.state == "cancelled" and queued.done == 4
    assert queued.finished_at is not None and sitemap._pending == {"c": 1}
    sitemap.cancel_import(queued)  # twice counts once
    assert sitemap._pending == {"c": 1}
    running = sitemap.ImportStatus("r", "u", "", 4, time.time(), begun=True, collection="c")
    sitemap.cancel_import(running)
    assert running.state == "cancelling" and sitemap._pending == {"c": 1}


def test_a_queued_import_cancelled_never_fetches_when_the_worker_reaches_it(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from api import sitemap

    fetched: list[str] = []
    monkeypatch.setattr(sitemap, "_pending", {})
    monkeypatch.setattr(sitemap, "_import_pages", lambda pages, job, status: fetched.extend(pages))

    class OneWorker:
        def __init__(self) -> None:
            self.runs: list[Any] = []

        def submit(self, run: Any) -> None:
            self.runs.append(run)

    worker = OneWorker()
    monkeypatch.setattr(sitemap, "_executor", lambda: worker)
    job = SimpleNamespace(
        queue=SimpleNamespace(ingest_service=SimpleNamespace(settings=make_test_settings())),
        reread=None,
    )
    status = sitemap.start_page_import(["https://a/1"], job)  # type: ignore[arg-type]
    assert sitemap.importing_into(status.collection)
    sitemap.cancel_import(status)
    assert not sitemap.importing_into(status.collection) and status.state == "cancelled"
    worker.runs[0]()
    assert fetched == [] and not status.begun and sitemap._pending == {}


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
