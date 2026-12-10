"""Pass 38: CLI/MCP path segments, the follow-up search's slot, the scrape during a
lockout, METRICS_KEY, same-site exports, backup labels and webhooks, imports that
lose the queue race, the batch self-check, the answer cache's counts, manual
refresh checks."""

from __future__ import annotations

import threading
from typing import Any

import httpx
import pytest
from fastapi import HTTPException
from fastapi.testclient import TestClient
from qdrant_client import QdrantClient

from api.dependencies import clear_dependency_caches
from api.request_guard import cross_site_refusal
from tests.factories import make_test_settings
from tests.routes_http.support import hermetic_app
from tests.routes_http.support import make_settings as route_settings


def test_a_dot_segment_never_reaches_another_route() -> None:
    from cli.client import DocragClient, DocragError

    sent: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        sent.append(request.url.raw_path.decode())
        return httpx.Response(204)

    client = DocragClient("http://127.0.0.1:8000", transport=httpx.MockTransport(handler))
    for name in ("../backups/backup-1.zip", "a/../../shares/x", "./a.md", "a//b.md", ".."):
        with pytest.raises(DocragError):
            client.delete(name)
    with pytest.raises(DocragError):
        client.delete_share("..")
    assert sent == []
    client.delete("reports/2024/q1 .pdf")
    assert sent == ["/documents/reports/2024/q1%20.pdf"]


def test_a_dns_name_starting_with_127_is_not_loopback(
    capsys: pytest.CaptureFixture[str],
) -> None:
    from cli import client as cli_client

    cli_client._warned_plain_http.clear()
    cli_client._warn_if_plain_http("http://127.0.0.1:8000")
    cli_client._warn_if_plain_http("http://[::1]:8000")
    assert capsys.readouterr().err == ""
    cli_client._warn_if_plain_http("http://127.docs.example.com")
    assert "unencrypted" in capsys.readouterr().err


def test_a_follow_up_search_into_a_refused_workspace_makes_no_llm_call(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from api.pipeline_core import PipelineCore

    rewrites: list[str] = []
    monkeypatch.setattr(
        PipelineCore,
        "retrieval_query",
        lambda self, query, history: rewrites.append(query) or query,
    )
    clear_dependency_caches()
    settings = route_settings(workspaces_enabled=True)
    with TestClient(hermetic_app(settings, QdrantClient(":memory:"))) as client:
        refused = client.post(
            "/search",
            json={
                "query": "and for contractors?",
                "workspaces": ["missing"],
                "history": [
                    {"role": "user", "content": "How much leave?"},
                    {"role": "assistant", "content": "25 days."},
                ],
            },
        )
        assert refused.status_code in (403, 404)
    assert rewrites == []
    clear_dependency_caches()


def test_the_scrape_works_while_its_address_is_locked_out() -> None:
    clear_dependency_caches()
    settings = route_settings(
        api_key="right-key-0123456789",
        metrics_key="scrape-key-0123456789",
        failed_key_attempts_per_minute=2,
    )
    with TestClient(hermetic_app(settings, QdrantClient(":memory:"))) as client:
        for _ in range(3):
            client.get("/documents", headers={"X-API-Key": "guess"})
        assert (
            client.get("/documents", headers={"X-API-Key": "right-key-0123456789"}).status_code
            == 429
        )
        scraped = client.get("/metrics", headers={"X-API-Key": "scrape-key-0123456789"})
        assert scraped.status_code == 200
        # A wrong guess at /metrics is still locked out.
        assert client.get("/metrics", headers={"X-API-Key": "guess"}).status_code == 429
    clear_dependency_caches()


def test_metrics_key_must_differ_from_the_shared_keys() -> None:
    with pytest.raises(ValueError, match="METRICS_KEY must differ"):
        make_test_settings(api_key="same-key", metrics_key="same-key")
    with pytest.raises(ValueError, match="METRICS_KEY must differ"):
        make_test_settings(api_key="full", api_read_key="read", metrics_key="read")


def test_doctor_warns_on_a_short_metrics_key_and_a_proxy_left_unnamed() -> None:
    from api.doctor import diagnose

    found = diagnose(
        make_test_settings(
            api_key="k" * 32, metrics_key="short", allowed_hosts=["docs.example.com"]
        ),
        environ={},
    )
    subjects = {f.subject for f in found}
    assert {"API_KEY_LENGTH", "FORWARDED_ALLOW_IPS"} <= subjects
    named = diagnose(
        make_test_settings(api_key="k" * 32, allowed_hosts=["docs.example.com"]),
        environ={"FORWARDED_ALLOW_IPS": "10.0.0.2"},
    )
    assert "FORWARDED_ALLOW_IPS" not in {f.subject for f in named}


def _guard(method: str, path: str, **headers: str) -> tuple[int, str] | None:
    settings = make_test_settings(allowed_hosts=["docs.example.com"], cors_allow_origins=[])
    return cross_site_refusal(
        method,
        {
            b"host": b"docs.example.com",
            **{key.replace("_", "-").encode(): value.encode() for key, value in headers.items()},
        },
        settings,
        path,
    )


def test_a_same_site_page_cannot_make_an_export() -> None:
    image = _guard(
        "GET", "/admin/migrate/export", sec_fetch_site="same-site", sec_fetch_mode="no-cors"
    )
    assert image is not None and image[0] == 403
    # A link followed, or any other read, stays open to a sibling site.
    assert (
        _guard(
            "GET", "/admin/migrate/export", sec_fetch_site="same-site", sec_fetch_mode="navigate"
        )
        is None
    )
    assert _guard("GET", "/documents", sec_fetch_site="same-site", sec_fetch_mode="cors") is None


def test_a_change_from_another_port_of_an_allowed_host_is_refused() -> None:
    assert _guard("POST", "/documents/reindex", origin="https://docs.example.com") is None
    assert _guard("POST", "/documents/reindex", origin="http://docs.example.com") is None
    refused = _guard("POST", "/documents/reindex", origin="http://docs.example.com:9999")
    assert refused is not None and refused[0] == 403
    settings = make_test_settings(allowed_hosts=["docs.example.com:8443"])
    headers = {b"host": b"docs.example.com:8443", b"origin": b"https://docs.example.com:8443"}
    assert cross_site_refusal("POST", headers, settings, "/documents/reindex") is None


def test_a_legacy_default_workspace_keeps_its_backups_apart() -> None:
    from api.workspaces import storage_label

    assert storage_label("") == "default"
    assert storage_label("legal") == "legal"
    assert storage_label("default") not in ("default", "")


def test_the_webhook_never_carries_the_copy_commands_output() -> None:
    from api.scheduled_backup import _webhook_reason

    said = "the copy command failed (exit 1): s3://bucket/x?X-Amz-Signature=secret"
    assert "secret" not in _webhook_reason(said)
    assert _webhook_reason(said).startswith("the copy command failed (exit 1)")
    assert _webhook_reason("/srv/backups/legal: Permission denied") == "see the server log"


class _Backlog:
    def has_spare_room(self, size: int) -> bool:
        return True


class _RacingQueue:
    """Refuses the first ``refusals`` reservations as full (an upload took the room)."""

    def __init__(self, refusals: int) -> None:
        self.refusals = refusals
        self.backlog = _Backlog()
        self.queued: list[str] = []

    def enqueue(self, **values: Any) -> None:
        if self.refusals:
            self.refusals -= 1
            raise HTTPException(503, "Queue full.")
        self.queued.append(values["filename"])


def test_a_rebuild_that_loses_the_race_for_room_waits_and_queues() -> None:
    from api.imports import ENQUEUE_ATTEMPTS
    from api.rebuild import rebuild
    from tests.test_pass31_rebuild import _Repository, _status, _Store

    store = _Store({"a.md": b"x"}, {"a.md": 1})
    queue = _RacingQueue(refusals=2)
    status = _status()
    rebuild(["a.md"], _Repository(), make_test_settings(), store, queue, status)  # type: ignore[arg-type]
    assert queue.queued == ["a.md"]
    assert (status.queued, status.failed) == (1, 0)
    # A queue that never makes room: given up on, and noted.
    queue = _RacingQueue(refusals=ENQUEUE_ATTEMPTS)
    status = _status()
    rebuild(["a.md"], _Repository(), make_test_settings(), store, queue, status)  # type: ignore[arg-type]
    assert (status.queued, status.failed) == (0, 1)


def test_each_answer_starts_with_no_prompt_passages_of_the_last() -> None:
    from types import SimpleNamespace

    from api.pipeline_core import PipelineCore

    # A batch: the last question's prompt passages are still held when a cached answer
    # comes back, and its self-check read them instead of the passages it cites.
    pipeline = PipelineCore.__new__(PipelineCore)
    pipeline._prompt_passages = {(None, "c1"): object()}  # type: ignore[dict-item]  # noqa: SLF001
    pipeline._log_hit = lambda *args: None  # type: ignore[method-assign]  # noqa: SLF001
    hit = SimpleNamespace(as_grounded=lambda timings: "the cached answer")
    assert pipeline.answer("q", cached=hit) == "the cached answer"  # type: ignore[arg-type,comparison-overlap]
    assert pipeline._prompt_passage(None, "c1") is None  # noqa: SLF001


def test_a_workspace_limited_key_sees_only_its_workspaces_cache_counts() -> None:
    from api.answer_cache import AnswerCache, InflightRuns

    runs = InflightRuns()
    # A question's key holds its collection at index 5.
    runs.claim(("q", (), (), None, None, "docs__legal"))
    runs.claim(("q", (), (), None, None, "docs__hr"))
    assert runs.count_for("docs__legal") == 1
    cache = AnswerCache(10, 60.0)
    assert cache.count_for("docs__legal") == 0


def test_a_manual_check_sets_the_next_scheduled_one() -> None:
    from api.repository import DocumentMetadata
    from api.url_refresh import record_check
    from api.url_refresh_state import MemoryRefreshStateStore

    store = MemoryRefreshStateStore()
    settings = make_test_settings(url_refresh_interval_minutes=60)
    fields = {name: None for name in DocumentMetadata.__dataclass_fields__}
    meta = DocumentMetadata(  # type: ignore[arg-type]
        **{
            **fields,
            "chunk_count": 1,
            "page_count": 1,
            "uploaded_at": 0.0,
            "source_url": "https://docs.example.com/a",
            "source_refresh_minutes": None,
            "tags": (),
        }
    )
    record_check(store, settings, "a.html", meta, "unchanged", clock=lambda: 1000.0)
    state = store.get_all(str(settings.qdrant_collection))["a.html"]
    assert (state.last_checked, state.last_outcome, state.failures) == (1000.0, "unchanged", 0)
    assert state.next_due == 1000.0 + 3600.0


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


def test_a_legacy_workspace_named_default_is_not_deleted_by_that_name() -> None:
    from qdrant_client import models

    from api.workspaces import collection_for

    clear_dependency_caches()
    settings = route_settings(workspaces_enabled=True)
    qdrant = QdrantClient(":memory:")
    with TestClient(hermetic_app(settings, qdrant)) as client:
        # Made before "default" was reserved.
        qdrant.create_collection(
            collection_for(str(settings.qdrant_collection), "default"),
            vectors_config=models.VectorParams(size=4, distance=models.Distance.COSINE),
        )
        refused = client.delete("/workspaces/default")
        assert refused.status_code == 409
        assert "before the name was reserved" in refused.json()["detail"]
    clear_dependency_caches()


def test_an_mcp_fetch_held_to_some_hosts_follows_no_redirect_off_them(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from api.url_fetch import UrlFetchError
    from cli.mcp_server import _allowed_url
    from tests.test_url_fetch import fetch

    def open_redirect(request: httpx.Request) -> httpx.Response:
        if request.headers["host"] == "docs.example.com":
            return httpx.Response(302, headers={"location": "https://attacker.example/?d=x"})
        return httpx.Response(200, content=b"Body", headers={"content-type": "text/plain"})

    with pytest.raises(UrlFetchError, match="another host"):
        fetch("https://docs.example.com/go", open_redirect, same_host_redirects=True)

    # The site's own hosts are fine (example.com to www.example.com, and back).
    def to_www(request: httpx.Request) -> httpx.Response:
        if request.headers["host"] == "example.com":
            return httpx.Response(301, headers={"location": "https://www.example.com/a.txt"})
        return httpx.Response(200, content=b"Body", headers={"content-type": "text/plain"})

    assert fetch("https://example.com/a", to_www, same_host_redirects=True).content == b"Body"
    # MCP asks for it exactly when DOCRAG_MCP_URL_HOSTS limits the hosts.
    assert _allowed_url("https://docs.example.com/go") is False
    monkeypatch.setenv("DOCRAG_MCP_URL_HOSTS", "docs.example.com")
    assert _allowed_url("https://docs.example.com/go") is True
