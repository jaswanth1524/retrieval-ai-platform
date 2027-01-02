"""Structured extraction (EXTRACTION_ENABLED, POST /extractions)."""

from __future__ import annotations

import time
from collections.abc import Generator
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from qdrant_client import QdrantClient

from api.dependencies import clear_dependency_caches, get_generator
from api.extraction import field_groups, parse_extraction
from api.reranking import RerankedChunk
from tests.helpers.extraction import FIELDS, PASSAGES, contract_passage
from tests.routes_http.support import FakeGenerator, hermetic_app, make_settings, upload_and_wait


def test_each_field_is_read_with_its_sources_or_marked_missing_or_unsupported() -> None:
    reply = "value: 40,000 EUR [1]\nstart_date: NOT FOUND"
    found, missing = parse_extraction(reply, FIELDS, PASSAGES)
    assert (found.status, found.value) == ("found", "40,000 EUR")
    assert [source.chunk_id for source in found.sources] == ["c1"]
    assert found.sources[0].spans and "40,000" in found.sources[0].spans[0].quote
    assert missing.status == "not_found" and missing.value is None

    uncited = parse_extraction(
        "- **Value**: 40,000 EUR\nstart_date: 1 March 2026 [2]", FIELDS, PASSAGES
    )
    assert [(item.status, item.value) for item in uncited] == [
        ("unsupported", "40,000 EUR"),
        ("found", "1 March 2026"),
    ]
    as_json = parse_extraction('{"value": "40,000 EUR [1]"}', FIELDS, PASSAGES)
    assert [item.status for item in as_json] == ["found", "not_found"]


def test_a_long_document_is_read_through_each_fields_best_passages() -> None:
    whole = [contract_passage(n, f"passage {n} " + "x" * 50) for n in range(1, 11)]
    assert field_groups(whole, 10_000, FIELDS, lambda _query: []) == [(FIELDS, whole)]
    searched: list[str] = []

    def search(query: str) -> list[RerankedChunk]:
        searched.append(query)
        return [whole[7], whole[2]] if "value" in query else [whole[5]]

    # A passage here takes about 117 of the budget, with the header it is sent under.
    ((asked, picked),) = field_groups(whole, 400, FIELDS, search)
    assert asked == FIELDS
    assert searched == ["value the contract value", "start date"]
    assert [chunk.chunk_id for chunk in picked] == ["c3", "c6", "c8"]


@pytest.fixture
def client(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Generator[TestClient]:
    clear_dependency_caches()
    settings = make_settings(extraction_enabled=True)
    monkeypatch.setattr("api.main.get_app_settings", lambda: settings)
    monkeypatch.setattr("api.dependencies.get_app_settings", lambda: settings)
    app = hermetic_app(settings, QdrantClient(":memory:"))
    app.dependency_overrides[get_generator] = lambda: FakeGenerator(
        "value: 40,000 EUR [1]\nstart_date: NOT FOUND"
    )
    with TestClient(app) as test_client:
        yield test_client
    monkeypatch.undo()
    clear_dependency_caches()


def _finished(client: TestClient, extraction_id: str) -> dict[str, Any]:
    for _ in range(200):
        body: dict[str, Any] = client.get(f"/extractions/{extraction_id}").json()
        if body["state"] in ("done", "cancelled", "failed"):
            return body
        time.sleep(0.05)
    raise AssertionError("the extraction never finished")


def test_an_extraction_job_returns_a_cited_row_per_document(client: TestClient) -> None:
    assert (
        upload_and_wait(client, "c.md", b"# Terms\nThe total value is 40,000 EUR.")["state"]
        == "done"
    )
    started = client.post(
        "/extractions",
        json={
            "fields": [{"name": "value"}, {"name": "start_date"}],
            "filenames": ["c.md", "nope.md"],
        },
    )
    assert started.status_code == 202, started.text
    body = _finished(client, started.json()["extraction_id"])
    assert body["state"] == "done" and body["fields"] == ["value", "start_date"]
    row, missing = body["rows"]
    assert [(value["field"], value["status"], value["value"]) for value in row["values"]] == [
        ("value", "found", "40,000 EUR"),
        ("start_date", "not_found", None),
    ]
    assert row["values"][0]["sources"][0]["filename"] == "c.md"
    assert missing["filename"] == "nope.md" and missing["error"]

    duplicate = client.post(
        "/extractions", json={"fields": [{"name": "a"}, {"name": "A"}], "filenames": ["c.md"]}
    )
    assert duplicate.status_code == 422
    assert client.get("/extractions/unknown").status_code == 404


def test_it_is_off_by_default() -> None:
    settings = make_settings()
    with TestClient(hermetic_app(settings, QdrantClient(":memory:"))) as client:
        off = client.post("/extractions", json={"fields": [{"name": "a"}], "filenames": ["c.md"]})
        assert off.status_code == 404
        assert client.get("/config").json()["extraction_enabled"] is False


class _ExtractClient:
    def __init__(self) -> None:
        self.started: tuple[Any, ...] = ()

    def start_extraction(
        self, fields: list[dict[str, str]], filenames: list[str]
    ) -> dict[str, Any]:
        self.started = (fields, filenames)
        return {"extraction_id": "x1", "total": 2}

    def extraction(self, extraction_id: str) -> dict[str, Any]:
        return {
            "state": "done",
            "fields": ["value"],
            "rows": [
                {
                    "filename": "a.pdf",
                    "values": [
                        {
                            "field": "value",
                            "status": "found",
                            "value": "40",
                            "sources": [{"page": 3}],
                        }
                    ],
                },
                {"filename": "b.pdf", "error": "No indexed document by that name."},
            ],
        }


def test_the_cli_writes_the_table_as_csv() -> None:
    import argparse
    import io

    from cli.document_commands import cmd_extract

    client = _ExtractClient()
    out = io.StringIO()
    args = argparse.Namespace(
        field=["value=the total"], doc=["a.pdf", "b.pdf"], format="csv", poll=0.0
    )
    assert cmd_extract(client, args, out) == 1  # type: ignore[arg-type]
    assert client.started == ([{"name": "value", "description": "the total"}], ["a.pdf", "b.pdf"])
    assert out.getvalue().splitlines() == [
        "document,value,value (source),error",
        "a.pdf,40,p. 3,",
        "b.pdf,,,No indexed document by that name.",
    ]


def test_every_route_but_the_open_ones_goes_through_the_guard() -> None:
    """/extractions was left out of GUARDED_PREFIXES: its own key check held, but the
    guard's (proxy sign-in, rate limit, body size, failed keys, cross-site) never ran,
    and a user signed in through the proxy got a 401. Any new route left out fails here."""

    from api.main import create_app
    from api.request_guard import is_guarded_path

    def paths(routes: Any) -> Any:
        for route in routes:
            if hasattr(route, "original_router"):
                yield from paths(route.original_router.routes)
            elif getattr(route, "path", None):
                yield route.path

    open_paths = {"/health", "/health/ready", "/config"}
    unguarded = {
        path
        for path in paths(create_app().routes)
        if path not in open_paths and not is_guarded_path(path.split("{")[0].rstrip("/"))
    }
    assert unguarded == set()


def test_a_user_signed_in_through_the_proxy_can_extract(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    secret = "s" * 40
    clear_dependency_caches()
    settings = make_settings(
        api_key="k" * 32,
        trusted_header_user="Remote-User",
        trusted_header_secret=secret,
        extraction_enabled=True,
    )
    monkeypatch.setattr("api.main.get_app_settings", lambda: settings)
    monkeypatch.setattr("api.dependencies.get_app_settings", lambda: settings)
    with TestClient(hermetic_app(settings, QdrantClient(":memory:"))) as client:
        started = client.post(
            "/extractions",
            json={"fields": [{"name": "value"}], "filenames": ["c.md"]},
            headers={"Remote-User": "alice", "X-DocRAG-Proxy-Secret": secret},
        )
    monkeypatch.undo()
    clear_dependency_caches()
    assert started.status_code == 202, started.text


def test_a_value_that_says_not_found_is_still_a_value() -> None:
    (value, missing) = parse_extraction(
        "value: Page not found (404) [1]\nstart_date: NOT FOUND.",
        FIELDS,
        [contract_passage(1, "The server answers: Page not found (404).")],
    )
    assert (value.status, value.value) == ("found", "Page not found (404)")
    assert missing.status == "not_found"


def test_each_document_waits_its_turn_at_the_local_model(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    import api.extraction as extraction

    waited: list[str] = []
    original = extraction.wait_for_model

    def counting(settings: Any, should_stop: Any) -> Any:
        waited.append("x")
        return (yield from original(settings, should_stop))

    monkeypatch.setattr(extraction, "wait_for_model", counting)
    assert upload_and_wait(client, "c.md", b"# Terms\nThe value is 1.")["state"] == "done"
    started = client.post(
        "/extractions", json={"fields": [{"name": "value"}], "filenames": ["c.md"]}
    )
    _finished(client, started.json()["extraction_id"])
    assert waited == ["x"]


def test_a_versions_text_counts_against_the_rate_limit() -> None:
    from api.request_guard import is_rate_limited

    assert is_rate_limited("GET", "/documents/a.md/versions/123/text")
    assert is_rate_limited("GET", "/documents/a.md/versions/current/text")
    assert not is_rate_limited("GET", "/documents/a.md/versions")


ROOT = Path(__file__).resolve().parents[1]


def test_extractions_stop_with_the_server_and_their_workspace(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from api.routes import workspaces
    from api.routes.extraction import extraction_store

    job = extraction_store().add("docrag_documents__legal", ["c.md"])
    assert job is not None
    try:
        source = Path(workspaces.__file__).read_text()
        assert "extraction_store().abort(" in source
        assert "extraction_store().abort()" in (ROOT / "api/main.py").read_text()
        extraction_store().abort("docrag_documents__legal")
        assert job.abort.is_set() and job.cancel.is_set()
    finally:
        job.state = "cancelled"
