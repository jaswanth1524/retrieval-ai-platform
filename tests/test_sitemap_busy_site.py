"""A site that answers 429 or 503 while its sitemap's pages are fetched is waited for."""

from __future__ import annotations

import email.utils
import threading
import time
from types import SimpleNamespace
from typing import Any

import httpx
import pytest

from api import sitemap
from api.url_fetch import (
    URL_FETCH_MAX_CONCURRENT,
    FetchedDocument,
    UrlFetchError,
    fetch_document,
    fetch_slots,
)
from tests.factories import make_test_settings, wait_until
from tests.test_url_fetch import resolver, transport

A, B, C, D = (f"https://example.com/{name}" for name in "abcd")


class Site:
    """Pages with the answers they give first: (status, Retry-After); negative: always."""

    def __init__(self, **busy: list[tuple[int, str | None]]) -> None:
        self.busy = busy
        self.asked: list[str] = []
        self.settings = make_test_settings(url_ingest_enabled=True)

    def answer(self, request: httpx.Request) -> httpx.Response:
        name = request.url.path.strip("/")
        self.asked.append(name)
        waiting = self.busy.get(name)
        if waiting:
            always = waiting[0][0] < 0
            status, after = waiting[0] if always else waiting.pop(0)
            headers = {} if after is None else {"retry-after": after}
            return httpx.Response(abs(status), headers=headers)
        return httpx.Response(200, content=b"text", headers={"content-type": "text/plain"})

    def fetch(self, url: str, room: Any, etag: Any, modified: Any) -> FetchedDocument:
        return fetch_document(
            url, self.settings, resolve=resolver({}), transport=transport(self.answer)
        )

    def job(self) -> Any:
        return SimpleNamespace(
            queue=SimpleNamespace(
                ingest_service=SimpleNamespace(settings=self.settings),
                backlog=SimpleNamespace(has_room=lambda size: True),
                enqueue=lambda **given: SimpleNamespace(filename=given["filename"], job_id="j"),
            ),
            raw_store=None,
            tags=None,
            refresh_minutes=None,
            known={},
            indexed={},
            lastmods={},
            still_ours=None,
            keep_final_url=None,
            fetch=self.fetch,
        )

    def run(self, *pages: str) -> tuple[sitemap.ImportStatus, list[float]]:
        waits: list[float] = []
        status = sitemap.ImportStatus("i", "u", "", len(pages), time.time())
        sitemap._import_pages(list(pages), self.job(), sleep=waits.append, status=status)
        return status, waits


ALWAYS: list[tuple[int, str | None]] = [(-429, "30")]


def test_a_page_refused_for_now_is_asked_for_again_after_the_wait_it_names() -> None:
    site = Site(a=[(429, "7"), (503, "2")])
    status, waits = site.run(A, B)
    assert (status.queued, status.failed, status.problems) == (2, 0, [])
    assert waits == [7.0, 2.0] and site.asked == ["a", "a", "a", "b"]


def test_without_a_time_the_pause_is_short_and_grows() -> None:
    status, waits = Site(a=[(429, None), (429, "soon"), (503, None)]).run(A)
    assert status.queued == 1
    assert waits == sorted(set(waits)) and len(waits) == 3 and sum(waits) < 60


def test_a_date_is_read_and_a_long_wait_is_capped() -> None:
    at = email.utils.formatdate(time.time() + 40, usegmt=True)
    past = email.utils.formatdate(time.time() - 400, usegmt=True)
    _, waits = Site(a=[(429, at), (429, "86400"), (429, past)]).run(A)
    assert 30 < waits[0] <= 40
    assert waits[1] == sitemap.MAX_BUSY_WAIT_SECONDS and 0 < waits[2] <= 1


def test_a_site_that_stays_busy_is_left_alone_and_the_pages_are_listed() -> None:
    site = Site(a=ALWAYS, b=ALWAYS)
    status, waits = site.run(A, B, C, D)
    assert status.failed == 4 and status.queued == 0
    assert set(site.asked) == {"a", "b"}  # the rest aren't asked for at all
    assert len(site.asked) <= 8 and sum(waits) <= sitemap.MAX_BUSY_TOTAL_SECONDS
    assert [problem.split(": ")[0] for problem in status.problems] == [A, B, C, D]
    assert "429" in status.problems[0]
    # Not asked for: first in line when the sitemap is added again.
    assert C not in status.tried and A not in status.tried


def test_one_page_that_is_always_unavailable_does_not_stop_the_rest() -> None:
    status, _ = Site(a=[(-503, None)], c=[(-503, None)]).run(A, B, C, D)
    assert (status.queued, status.failed) == (2, 2)


def test_other_failures_are_not_waited_for() -> None:
    status, waits = Site(a=[(500, "9")], b=[(404, None)]).run(A, B)
    assert (status.failed, waits) == (2, [])


def test_a_cancel_ends_the_wait_and_no_fetch_slot_is_held() -> None:
    site = Site(a=[(-429, "100")])
    status = sitemap.ImportStatus("i", "u", "", 2, time.time())
    worker = threading.Thread(
        target=sitemap._import_pages, args=([A, B], site.job()), kwargs={"status": status}
    )
    worker.start()
    wait_until(lambda: site.asked == ["a"])
    time.sleep(0.1)
    held = [fetch_slots.acquire(blocking=False) for _ in range(URL_FETCH_MAX_CONCURRENT)]
    for _ in filter(None, held):
        fetch_slots.release()
    assert all(held)
    status.cancel.set()
    worker.join(timeout=5)
    assert not worker.is_alive()
    assert (status.cancelled_pages, status.failed) == (2, 0)


def test_a_single_url_still_answers_at_once() -> None:
    with pytest.raises(UrlFetchError, match="answered 429; nothing was fetched"):
        Site(a=[(429, "7")]).fetch(A, None, None, None)
