"""What the latest traced questions would have got under another bar."""

from __future__ import annotations

import threading
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from qdrant_client import QdrantClient

from api.dependencies import clear_dependency_caches
from tests.helpers.servers import ask_question, settings_client
from tests.helpers.traces import cut_off_trace
from tests.routes_http.support import hermetic_app, upload_and_wait
from tests.routes_http.support import make_settings as route_settings


@pytest.fixture
def client() -> Iterator[TestClient]:
    yield from settings_client(answer_cache_size=16)


def test_what_if_tries_a_bar_on_the_latest_traced_questions(client: TestClient) -> None:
    assert upload_and_wait(client, "guide.md", b"# Guide\nalpha beta gamma")["state"] == "done"
    for question in ("What is alpha?", "What is beta?"):
        ask_question(client, question, use_cache=False)

    # Both answered; at a bar nothing clears, neither would be.
    strict = client.post(
        "/traces/what-if", json={"rerank_min_score": 1.0, "only_unanswered": False}
    )
    assert strict.status_code == 200, strict.text
    body = strict.json()
    assert (body["checked"], body["would_answer"], body["newly_unanswered"]) == (2, 0, 2)
    assert body["settings"] == {"rerank_min_score": 1.0}
    assert {item["question"] for item in body["items"]} == {"What is alpha?", "What is beta?"}
    # Only the unanswered ones (none here).
    assert client.post("/traces/what-if", json={}).json()["checked"] == 0
    assert client.post("/traces/what-if", json={"limit": 0}).status_code == 422


def test_the_cli_runs_a_what_if(client: TestClient) -> None:
    import io

    from cli.__main__ import main
    from cli.client import DocragClient

    assert upload_and_wait(client, "guide.md", b"# Guide\nalpha beta gamma")["state"] == "done"
    ask_question(client, "What is alpha?")
    docrag = DocragClient("http://testserver", None, http=client, sleep=lambda _: None)
    out = io.StringIO()
    assert main(["traces", "what-if", "--min-score", "1.0", "--all"], client=docrag, out=out) == 0
    assert "0 of 1 would be answered (0 newly, 1 no longer)" in out.getvalue()


def test_the_what_if_reads_its_traces_in_one_go(tmp_path: Path) -> None:
    from api.trace_archive import TraceArchive
    from api.tracing import TraceStore
    from tests.routes_http.test_http_cost_and_traces import _trace

    archive = TraceArchive(str(tmp_path / "traces.db"), max_rows=100)
    for name in ("a", "b", "c"):
        archive.add(_trace(name))
    store = TraceStore(max_retained=5, archive=archive)
    store.add(_trace("m"))
    reads: list[str] = []
    original = archive.get_many
    archive.get_many = lambda ids: reads.append(",".join(ids)) or original(ids)  # type: ignore[method-assign]
    found = store.get_many(["m", "a", "c", "gone", "a"])
    assert sorted(found) == ["a", "c", "m"]
    assert reads == ["a,c,gone,a"]
    assert found["a"].question == "question a"
    assert store.get_many(["m"]).keys() == {"m"} and reads == ["a,c,gone,a"]


def test_what_if_rows_are_chosen_in_the_archive(tmp_path: Any) -> None:
    from dataclasses import replace

    from api.trace_archive import TraceArchive

    archive = TraceArchive(str(tmp_path / "t.db"), 100)
    base = replace(cut_off_trace(""), answer_status="answered", truncated=False)
    archive.add(replace(base, trace_id="ok", created_at=1.0))
    archive.add(replace(base, trace_id="summary", kind="summary", created_at=2.0))
    archive.add(replace(base, trace_id="spanned", spans=["a", "b"], created_at=3.0))
    archive.add(replace(base, trace_id="nostatus", answer_status=None, created_at=4.0))
    rows = archive.summaries(None, 10, None, replayable=True)
    assert [row.trace_id for row in rows] == ["ok"]


def test_a_what_if_refused_while_a_recheck_runs_costs_no_tokens(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import api.routes.traces as traces

    charged: list[int] = []
    monkeypatch.setattr(traces, "charge_runs", lambda request, runs, counted: charged.append(runs))
    clear_dependency_caches()
    lock: threading.Lock = traces._recheck_running  # noqa: SLF001
    with TestClient(hermetic_app(route_settings(), QdrantClient(":memory:"))) as client:
        assert lock.acquire(blocking=False)
        try:
            refused = client.post("/traces/what-if", json={"rerank_min_score": 0.1})
        finally:
            lock.release()
        assert refused.status_code == 409
    assert charged == []
    clear_dependency_caches()
