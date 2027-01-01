"""Pass 15 tuning tools: a trace re-run under other ranking settings, relevance settings
per workspace, the answer cache's view and clear, and each candidate's leg ranks."""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from tests.helpers.servers import settings_client
from tests.routes_http.support import upload_and_wait


@pytest.fixture
def client() -> Iterator[TestClient]:
    yield from settings_client(trace_leg_ranks=True, answer_cache_size=16, workspaces_enabled=True)


def test_a_running_server_is_scored_through_its_search(client: TestClient, tmp_path: Path) -> None:
    from cli.client import DocragClient
    from eval.harness import RetrievalExample, main, run_retrieval_eval, server_ranker

    assert upload_and_wait(client, "guide.md", b"# Guide\nalpha beta gamma")["state"] == "done"
    docrag = DocragClient("http://testserver", None, http=client, sleep=lambda _: None)
    example = RetrievalExample(
        question="What is alpha?",
        relevant_filenames=frozenset({"guide.md"}),
        relevant_chunk_ids=frozenset(),
        reference=None,
    )

    result = run_retrieval_eval(
        [example],
        None,
        (1, 3),
        ranker=server_ranker(docrag, 3),
        fingerprint={"server": "http://testserver", "arm": "reranked"},
    )

    assert result["aggregate"]["filename"]["hit@1"] == 1.0
    assert result["fingerprint"]["server"] == "http://testserver"
    dataset = tmp_path / "set.jsonl"
    dataset.write_text('{"question": "q", "relevant_filenames": ["guide.md"]}\n')
    code = main(["retrieval", str(dataset), "--server", "http://x", "--baseline", str(dataset)])
    assert code == 2
