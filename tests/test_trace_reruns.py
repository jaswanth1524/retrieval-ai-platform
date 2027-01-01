"""A trace run again under the same or other ranking settings."""

from __future__ import annotations

from collections.abc import Iterator

import pytest
from fastapi.testclient import TestClient

from tests.helpers.servers import ask_question, settings_client
from tests.routes_http.support import upload_and_wait


@pytest.fixture
def client() -> Iterator[TestClient]:
    yield from settings_client(trace_leg_ranks=True, answer_cache_size=16, workspaces_enabled=True)


def test_a_trace_is_run_again_under_another_bar_and_compared(client: TestClient) -> None:
    assert upload_and_wait(client, "guide.md", b"# Guide\nalpha beta gamma")["state"] == "done"
    answered = ask_question(client, "What is alpha?")
    trace_id = answered["trace_id"]

    rerun = client.post(f"/traces/{trace_id}/rerun", json={"rerank_min_score": 1.0})
    assert rerun.status_code == 200, rerun.text
    body = rerun.json()
    assert body["query"] == "What is alpha?" and body["settings"] == {"rerank_min_score": 1.0}
    assert body["would_answer"] is False
    assert "rerank_min_score" in [s["name"] for s in body["diff"]["settings"]]
    assert body["candidates"]

    same = client.post(f"/traces/{trace_id}/rerun", json={}).json()
    assert same["would_answer"] is True and same["diff"]["settings"] == [
        s for s in same["diff"]["settings"] if s["name"] == "query_expansion_enabled"
    ]
    assert client.post("/traces/nope/rerun", json={}).status_code == 404
    bad = client.post(f"/traces/{trace_id}/rerun", json={"rerank_top_k": 0})
    assert bad.status_code == 422


def test_candidates_carry_their_leg_ranks_and_prompt_numbers(client: TestClient) -> None:
    assert upload_and_wait(client, "guide.md", b"# Guide\nalpha beta gamma")["state"] == "done"
    trace_id = ask_question(client, "What is alpha?")["trace_id"]

    candidates = client.get(f"/traces/{trace_id}").json()["candidates"]

    assert candidates and all(c["dense_rank"] is not None for c in candidates)
    selected = [c for c in candidates if c["selected_for_context"]]
    assert [c["source_number"] for c in selected] == list(range(1, len(selected) + 1))


def test_the_cli_runs_a_trace_again(client: TestClient) -> None:
    import io

    from cli.__main__ import main
    from cli.client import DocragClient

    assert upload_and_wait(client, "guide.md", b"# Guide\nalpha beta gamma")["state"] == "done"
    trace_id = ask_question(client, "What is alpha?")["trace_id"]
    docrag = DocragClient("http://testserver", None, http=client, sleep=lambda _: None)

    out = io.StringIO()
    assert main(["traces", "rerun", trace_id, "--min-score", "1.0"], client=docrag, out=out) == 0
    assert "weak matches only" in out.getvalue()
    out = io.StringIO()
    assert main(["traces", "rerun", trace_id], client=docrag, out=out) == 0
    assert "would answer with the settings it was asked with" in out.getvalue()


@pytest.fixture
def cached_client() -> Iterator[TestClient]:
    yield from settings_client(answer_cache_size=16)


def test_an_unchanged_rerun_repeats_the_question_as_asked(cached_client: TestClient) -> None:
    body = b"# Guide\n" + b"\n\n".join(
        f"## Part {n}\nalpha beta gamma fact {n} {'word ' * 40}".encode() for n in range(6)
    )
    assert upload_and_wait(cached_client, "guide.md", body)["state"] == "done"
    trace_id = ask_question(
        cached_client,
        "What is alpha?",
        max_context_chunks=1,
        rerank_top_k=2,
        strong_matches_only=True,
        passages_only=True,
    )["trace_id"]

    same = cached_client.post(f"/traces/{trace_id}/rerun", json={}).json()

    assert same["diff"]["settings"] == []
    assert same["diff"]["candidates"] == []
