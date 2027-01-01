"""Questions across workspaces: passages from each, citations naming their workspace, and
traces only for keys allowed every one."""

from __future__ import annotations

import json
from collections.abc import Iterator, Sequence
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from qdrant_client import QdrantClient

from api.dependencies import clear_dependency_caches, get_generator, get_reranker
from api.keys import key_table
from tests.helpers.answers import Says
from tests.routes_http.support import hermetic_app, keyed_client, upload_and_wait
from tests.routes_http.support import make_settings as route_settings


def test_a_search_spans_workspaces_and_names_each_passage_s(tmp_path: Path) -> None:
    keys = tmp_path / "keys.toml"
    keys.write_text(
        key_table("all", "all-key-1", "read", ["*"])
        + key_table("lee", "lee-key-2", "read", ["default"])
    )
    full = {"X-API-Key": "shared"}
    with keyed_client("shared", api_keys_file=str(keys), workspaces_enabled=True) as client:
        assert client.post("/workspaces", json={"name": "legal"}, headers=full).status_code == 201
        upload_and_wait(client, "leave.txt", b"Intro\nStaff get annual leave.", headers=full)
        upload_and_wait(
            client,
            "nda.txt",
            b"Intro\nThe NDA covers annual leave records.",
            headers={**full, "X-Workspace": "legal"},
        )
        body = {"query": "annual leave", "workspaces": ["default", "legal"]}
        found = client.post("/search", json=body, headers={"X-API-Key": "all-key-1"})
        assert found.status_code == 200, found.text
        results = found.json()["results"]
        assert {(r["filename"], r["workspace"]) for r in results} == {
            ("leave.txt", ""),
            ("nda.txt", "legal"),
        }
        scores = [r["rerank_score"] for r in results]
        assert scores == sorted(scores, reverse=True)
        assert [r["rank"] for r in results] == list(range(1, len(results) + 1))
        # A key kept out of one workspace is refused, unknown ones are 404.
        lee = client.post("/search", json=body, headers={"X-API-Key": "lee-key-2"})
        assert lee.status_code == 403
        missing = {"query": "leave", "workspaces": ["nope"]}
        assert client.post("/search", json=missing, headers=full).status_code == 404
        mixed = {"query": "leave", "workspaces": ["legal"], "explain": True}
        assert client.post("/search", json=mixed, headers=full).status_code == 422
        # Without it, a search stays in the request's workspace.
        plain = client.post("/search", json={"query": "annual leave"}, headers=full).json()
        assert {r["filename"] for r in plain["results"]} == {"leave.txt"}
        assert all(r.get("workspace") is None for r in plain["results"])


FULL = {"X-API-Key": "shared"}


ALL = {"X-API-Key": "all-key-1"}


HOME_ONLY = {"X-API-Key": "home-key-2"}


DOC = b"Intro\nStaff get annual leave of twenty-eight days."


@pytest.fixture
def client(tmp_path: Path) -> Iterator[TestClient]:
    keys = tmp_path / "keys.toml"
    keys.write_text(
        key_table("all", "all-key-1", "full", ["*"])
        + key_table("home", "home-key-2", "full", ["default"])
    )
    with keyed_client(
        "shared",
        {get_generator: lambda: Says("Staff get twenty-eight days [1] and the same [2].")},
        api_keys_file=str(keys),
        workspaces_enabled=True,
        trace_enabled=True,
        citation_retry_enabled=False,
        followups_enabled=False,
    ) as test_client:
        assert (
            test_client.post("/workspaces", json={"name": "legal"}, headers=FULL).status_code == 201
        )
        # The same file in both: the same chunk ids, told apart by workspace.
        upload_and_wait(test_client, "leave.txt", DOC, headers=FULL)
        upload_and_wait(test_client, "leave.txt", DOC, headers={**FULL, "X-Workspace": "legal"})
        yield test_client


def _stream_done(response: Any) -> dict[str, Any]:
    frames = [
        json.loads(line.removeprefix("data: "))
        for line in response.text.splitlines()
        if line.startswith("data: ")
    ]
    return next(frame for frame in frames if frame.get("type") == "done")


def test_an_answer_spans_workspaces_with_citations_naming_each(client: TestClient) -> None:
    body = {"question": "How much annual leave?", "workspaces": ["default", "legal"]}
    answered = client.post("/questions", json=body, headers=ALL)
    assert answered.status_code == 200, answered.text
    sources = answered.json()["sources"]
    assert {(s["filename"], s["workspace"]) for s in sources} == {
        ("leave.txt", ""),
        ("leave.txt", "legal"),
    }
    assert answered.json()["cached"] is False
    # Asked again: answered again, never from the cache.
    assert client.post("/questions", json=body, headers=ALL).json()["cached"] is False
    streamed = _stream_done(client.post("/questions/stream", json=body, headers=ALL))
    assert {(s["filename"], s["workspace"]) for s in streamed["sources"]} == {
        ("leave.txt", ""),
        ("leave.txt", "legal"),
    }
    # Without it, as before: no workspace on a citation.
    plain = client.post("/questions", json={"question": "How much annual leave?"}, headers=ALL)
    assert all(s.get("workspace") is None for s in plain.json()["sources"])


def test_a_key_kept_out_of_one_workspace_can_neither_ask_nor_read_the_trace(
    client: TestClient,
) -> None:
    body = {"question": "How much annual leave?", "workspaces": ["default", "legal"]}
    assert client.post("/questions", json=body, headers=HOME_ONLY).status_code == 403
    trace_id = client.post("/questions", json=body, headers=ALL).json()["trace_id"]
    # Stored in the request's workspace (the default), which the home-only key can use,
    # yet it quotes the legal workspace's passages: not found for it.
    assert client.get(f"/traces/{trace_id}", headers=HOME_ONLY).status_code == 404
    listed = client.get("/traces", headers=HOME_ONLY).json()["traces"]
    assert trace_id not in {row["trace_id"] for row in listed}
    exported = client.get("/traces/export", headers=HOME_ONLY).text
    assert trace_id not in exported
    detail = client.get(f"/traces/{trace_id}", headers=ALL)
    assert detail.status_code == 200
    assert trace_id in {
        row["trace_id"] for row in client.get("/traces", headers=ALL).json()["traces"]
    }
    # Neither continued nor rerun: each would read one workspace.
    rerun = client.post(f"/traces/{trace_id}/rerun", json={}, headers=ALL)
    assert rerun.status_code == 409
    cont = client.post("/questions/continue", json={"trace_id": trace_id}, headers=ALL)
    assert cont.status_code == 409


def test_workspaces_are_refused_where_they_mean_nothing(client: TestClient) -> None:
    batch = {"questions": ["leave?"], "workspaces": ["legal"]}
    assert client.post("/questions/batch", json=batch, headers=ALL).status_code == 422
    missing = {"question": "leave?", "workspaces": ["nope"]}
    assert client.post("/questions", json=missing, headers=ALL).status_code == 404


def test_an_answer_across_workspaces_leaves_no_trace_of_the_others_in_ratings_or_the_log(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from qdrant_client import QdrantClient

    from api.dependencies import clear_dependency_caches
    from tests.routes_http.support import hermetic_app, make_settings

    clear_dependency_caches()
    settings = make_settings(
        workspaces_enabled=True,
        trace_enabled=True,
        feedback_enabled=True,
        feedback_store_path=str(tmp_path / "feedback.db"),
        query_log_enabled=True,
        query_log_path=str(tmp_path / "queries.db"),
        citation_retry_enabled=False,
        followups_enabled=False,
    )
    monkeypatch.setattr("api.main.get_app_settings", lambda: settings)
    monkeypatch.setattr("api.dependencies.get_app_settings", lambda: settings)
    app = hermetic_app(settings, QdrantClient(":memory:"))
    app.dependency_overrides[get_generator] = lambda: Says("Two years [1].")
    with TestClient(app) as test_client:
        assert test_client.post("/workspaces", json={"name": "legal"}).status_code == 201
        upload_and_wait(
            test_client,
            "nda.txt",
            b"Intro\nAn NDA lasts two years.",
            headers={"X-Workspace": "legal"},
        )
        body = {"question": "How long is an NDA?", "workspaces": ["default", "legal"]}
        answered = test_client.post("/questions", json=body).json()
        assert answered["sources"], answered
        rating = {
            "trace_id": answered["trace_id"],
            "question": "How long is an NDA?",
            "answer_excerpt": "Two years.",
            "rating": "up",
        }
        assert test_client.post("/feedback", json=rating).status_code == 409
        plain = {**rating, "trace_id": None}
        assert test_client.post("/feedback", json=plain).status_code == 201
        logged = test_client.get("/query-log").json()["queries"]
        assert logged and all(not row["filenames"] for row in logged)
    monkeypatch.undo()
    clear_dependency_caches()


def test_a_trace_spanning_only_the_default_is_kept_from_a_key_without_it(tmp_path: Path) -> None:
    keys = tmp_path / "keys.toml"
    keys.write_text(
        key_table("both", "both-key-1", "full", ["default", "legal"])
        + key_table("legal", "legal-key-2", "full", ["legal"])
    )
    both = {"X-API-Key": "both-key-1", "X-Workspace": "legal"}
    legal_only = {"X-API-Key": "legal-key-2", "X-Workspace": "legal"}
    with keyed_client(
        "shared",
        {get_generator: lambda: Says("Twenty-eight days [1].")},
        api_keys_file=str(keys),
        workspaces_enabled=True,
        trace_enabled=True,
        citation_retry_enabled=False,
        followups_enabled=False,
    ) as test_client:
        assert (
            test_client.post("/workspaces", json={"name": "legal"}, headers=FULL).status_code == 201
        )
        upload_and_wait(test_client, "leave.txt", DOC, headers=FULL)
        # Asked in legal, searching the default workspace only: spans == [""].
        body = {"question": "How much annual leave?", "workspaces": ["default"]}
        trace_id = test_client.post("/questions", json=body, headers=both).json()["trace_id"]
        assert test_client.get(f"/traces/{trace_id}", headers=legal_only).status_code == 404
        listed = test_client.get("/traces", headers=legal_only).json()["traces"]
        assert trace_id not in {row["trace_id"] for row in listed}
        assert trace_id not in test_client.get("/traces/export", headers=legal_only).text
        assert test_client.get(f"/traces/{trace_id}", headers=both).status_code == 200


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


KEY = {"X-API-Key": "shared"}


LEGAL = {**KEY, "X-Workspace": "legal"}


class _Scores:
    """A cross-encoder scoring each passage by the first word it holds of ``by``."""

    def __init__(self, by: dict[str, float]) -> None:
        self.by = by
        self.queries: list[str] = []

    def score(self, query: str, documents: Sequence[str]) -> list[float]:
        self.queries.append(query)
        return [
            next((score for word, score in self.by.items() if word in document), 0.0)
            for document in documents
        ]


@pytest.fixture
def spanning() -> Iterator[Any]:
    """Two workspaces and a scoring reranker; the default one stays empty."""

    scores = _Scores({})
    with keyed_client(
        "shared",
        {get_generator: lambda: Says("It is so [1]."), get_reranker: lambda: scores},
        workspaces_enabled=True,
        citation_retry_enabled=False,
        followups_enabled=False,
        rerank_min_score=0.5,
        trace_enabled=True,
    ) as client:
        created = client.post("/workspaces", json={"name": "legal"}, headers=KEY)
        assert created.status_code == 201
        yield client, scores


BOTH = {"workspaces": ["default", "legal"]}


def test_an_empty_workspace_does_not_hide_the_others_closest_passages(spanning: Any) -> None:
    client, scores = spanning
    scores.by = {"NDA": -2.0}  # under the bar: only the closest passages are shown
    upload_and_wait(client, "nda.txt", b"Intro\nThe NDA lasts two years.", headers=LEGAL)

    alone = client.post("/questions", json={"question": "How long?"}, headers=LEGAL).json()
    assert [s["filename"] for s in alone["sources"]] == ["nda.txt"]

    asked = client.post("/questions", json={"question": "How long?", **BOTH}, headers=KEY).json()
    assert [s["filename"] for s in asked["sources"]] == ["nda.txt"]
    assert asked["weak_matches"] is True
    found = client.post("/search", json={"query": "How long?", **BOTH}, headers=KEY).json()
    assert [r["filename"] for r in found["results"]] == ["nda.txt"]
    assert found["weak_matches"] is True


def test_workspaces_that_all_find_nothing_are_not_called_a_weak_match(spanning: Any) -> None:
    client, _ = spanning
    found = client.post("/search", json={"query": "How long?", **BOTH}, headers=KEY).json()
    assert found["results"] == [] and found["weak_matches"] is False
    asked = client.post("/questions", json={"question": "How long?", **BOTH}, headers=KEY).json()
    assert asked["answer_status"] == "no_context" and asked["weak_matches"] is False


@pytest.mark.parametrize(
    "by", [{"ninety": 0.9, "eighty": 0.8}, {"ninety": -0.5, "eighty": -1.0}], ids=["strong", "weak"]
)
def test_an_archived_document_comes_second_across_workspaces_too(
    spanning: Any, by: dict[str, float]
) -> None:
    client, scores = spanning
    scores.by = by
    upload_and_wait(client, "fees_archived.txt", b"Fees\nThe fee is ninety euros.", headers=LEGAL)
    upload_and_wait(client, "fees_current.txt", b"Fees\nThe fee is eighty euros.", headers=KEY)

    def order(question: str) -> list[str]:
        asked = client.post("/questions", json={"question": question, **BOTH}, headers=KEY).json()
        trace = client.get(f"/traces/{asked['trace_id']}", headers=KEY).json()
        prompt = trace["prompt_messages"]
        text = "\n".join(str(message["content"]) for message in prompt)
        return sorted(("fees_archived.txt", "fees_current.txt"), key=text.index)

    assert order("What is the fee?") == ["fees_current.txt", "fees_archived.txt"]
    # A question about the past wants the old one.
    assert order("What was the previous fee?") == ["fees_archived.txt", "fees_current.txt"]


def test_a_file_in_another_searched_workspace_is_not_called_missing(spanning: Any) -> None:
    client, scores = spanning
    scores.by = {"NDA": -2.0}
    upload_and_wait(client, "nda.txt", b"Intro\nThe NDA lasts two years.", headers=LEGAL)
    body = {"question": "How long?", "strong_matches_only": True, **BOTH}

    def status(name: str) -> str:
        asked = client.post("/questions", json={**body, "filenames": [name]}, headers=KEY)
        return str(asked.json()["answer_status"])

    assert status("nda.txt") == "no_context"
    assert status("typo.txt") == "empty_scope"


def test_a_follow_up_search_keeps_the_original_wording_in_every_workspace(
    spanning: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    from api.pipeline_core import PipelineCore

    client, _ = spanning
    upload_and_wait(client, "nda.txt", b"Intro\nThe NDA lasts two years.", headers=LEGAL)
    monkeypatch.setattr(
        PipelineCore, "retrieval_query", lambda self, query, *_: "What is the NDA length?"
    )
    also: list[str | None] = []
    real = PipelineCore.retrieve

    def retrieve(self: Any, *args: Any, **kwargs: Any) -> Any:
        also.append(kwargs.get("also_search"))
        return real(self, *args, **kwargs)

    monkeypatch.setattr(PipelineCore, "retrieve", retrieve)
    history = [{"role": "user", "content": "NDA?"}, {"role": "assistant", "content": "Yes."}]
    body = {"query": "And how long does it last?", "history": history, **BOTH}
    found = client.post("/search", json=body, headers=KEY)
    assert found.json()["searched_as"] == "What is the NDA length?"
    assert also == ["And how long does it last?"] * 2
