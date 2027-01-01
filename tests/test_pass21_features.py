"""Pass 21: features."""

from __future__ import annotations

from typing import Any

from api.dependencies import clear_dependency_caches
from tests.helpers.answers import LEAVE_DOC, answering_client
from tests.routes_http.support import upload_and_wait


def test_calibrate_reports_and_applies_the_workspaces_suggested_bar(monkeypatch: Any) -> None:
    import api.routes.traces as trace_routes
    from api.relevance import ScoreReport

    def report(*args: Any, **kwargs: Any) -> ScoreReport:
        return ScoreReport(
            current_min_score=0.2,
            bin_edges=[0.0, 1.0],
            answered=[25],
            unanswered=[25],
            answered_count=25,
            unanswered_count=25,
            suggested_min_score=0.35,
            note="from 50 traced questions",
            would_change=4,
        )

    monkeypatch.setattr(trace_routes, "score_report", report)
    with answering_client("unused") as client:
        dry = client.post("/admin/calibrate", json={})
        assert dry.status_code == 200 and dry.json()["applied"] is False
        assert dry.json()["suggested_min_score"] == 0.35
        applied = client.post("/admin/calibrate", json={"apply": True}).json()
        assert applied["applied"] is True
        kept = client.get("/workspaces/default/settings").json()
        assert kept["settings"]["rerank_min_score"] == 0.35, kept

        monkeypatch.setattr(
            trace_routes,
            "score_report",
            lambda *a, **k: report().__class__(
                **{**report().__dict__, "suggested_min_score": None}
            ),
        )
        assert client.post("/admin/calibrate", json={"apply": True}).status_code == 409
    clear_dependency_caches()


def test_docrag_traces_report_apply_calibrates_the_workspace(monkeypatch: Any) -> None:
    import io

    import api.routes.traces as trace_routes
    from api.relevance import ScoreReport
    from cli.__main__ import main
    from cli.client import DocragClient

    monkeypatch.setattr(
        trace_routes,
        "score_report",
        lambda *a, **k: ScoreReport(0.2, [0.0, 1.0], [25], [25], 25, 25, 0.4, "ok", 3),
    )
    with answering_client("unused") as client:
        out = io.StringIO()
        code = main(
            ["traces", "report", "--apply"],
            client=DocragClient("http://testserver", None, http=client),
            out=out,
        )
        assert code == 0, out.getvalue()
        assert "applied: this workspace now uses RERANK_MIN_SCORE=0.4" in out.getvalue()
    clear_dependency_caches()


def test_a_sitemap_dry_run_lists_its_pages_and_fetches_none(monkeypatch: Any) -> None:
    import functools

    import httpx

    from api.url_fetch import fetch_document
    from tests.factories import wait_until
    from tests.helpers.servers import SITEMAP
    from tests.test_url_fetch import resolver, transport

    pages: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/sitemap.xml":
            return httpx.Response(200, content=SITEMAP, headers={"content-type": "text/xml"})
        pages.append(request.url.path)
        return httpx.Response(
            200,
            content=f"Intro\nThe page {request.url.path}".encode(),
            headers={"content-type": "text/plain"},
        )

    fake = functools.partial(fetch_document, resolve=resolver({}), transport=transport(handler))
    monkeypatch.setattr("api.routes.documents_url.fetch_document", fake)
    with answering_client("unused", url_ingest_enabled=True) as client:
        body = {"url": "https://example.com/sitemap.xml", "dry_run": True}
        dry = client.post("/documents/from-sitemap", json=body).json()
        assert dry["import_id"] is None and pages == []
        assert [(p["url"], p["state"]) for p in dry["pages"]] == [
            ("https://example.com/a.txt", "new"),
            ("https://example.com/b.txt", "new"),
        ]
        client.post("/documents/from-sitemap", json={"url": body["url"]})
        wait_until(lambda: len(client.get("/documents").json()["filenames"]) == 2)
        again = client.post("/documents/from-sitemap", json=body).json()
        assert {p["state"] for p in again["pages"]} == {"check"}
    clear_dependency_caches()


def test_docrag_dedupe_lists_and_deletes_copies() -> None:
    import io
    import json

    from cli.__main__ import main
    from cli.client import DocragClient

    with answering_client("unused") as client:
        for name in ("a.txt", "b.txt", "c.txt"):
            assert upload_and_wait(client, name, LEAVE_DOC)["state"] == "done"
        cli = DocragClient("http://testserver", None, http=client)
        out = io.StringIO()
        assert main(["dedupe"], client=cli, out=out) == 1
        assert "keep a.txt; copies: b.txt, c.txt" in out.getvalue()
        out = io.StringIO()
        assert main(["dedupe", "--delete", "--json"], client=cli, out=out) == 0
        assert json.loads(out.getvalue())["deleted"] == ["b.txt", "c.txt"]
        assert client.get("/documents").json()["filenames"] == ["a.txt"]
    clear_dependency_caches()


def test_the_duplicate_report_lists_identical_documents() -> None:
    with answering_client("unused") as client:
        for name in ("a.txt", "b.txt"):
            assert upload_and_wait(client, name, LEAVE_DOC)["state"] == "done"
        assert upload_and_wait(client, "c.txt", b"Other\nsomething else")["state"] == "done"
        report = client.get("/documents/duplicates").json()
        assert report["copies"] == 1
        (group,) = report["groups"]
        assert group["filenames"] == ["a.txt", "b.txt"] and group["chunk_count"] >= 1
    clear_dependency_caches()
