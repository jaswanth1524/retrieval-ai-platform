"""Pass 16 tuning fixes: a re-run repeats the question as it was asked, the query log
keeps a question's scope and kind, and the cache keys carry every setting a workspace
can change."""

from __future__ import annotations

from collections.abc import Iterator

import pytest
from fastapi.testclient import TestClient

from tests.helpers.servers import settings_client


@pytest.fixture
def client() -> Iterator[TestClient]:
    yield from settings_client(answer_cache_size=16)


def test_a_server_run_records_what_the_server_reports(client: TestClient) -> None:
    from cli.client import DocragClient
    from eval.harness import server_fingerprint
    from eval.metrics import baseline_shape_problems

    docrag = DocragClient("http://testserver", None, http=client, sleep=lambda _: None)
    fingerprint = server_fingerprint(docrag, "http://testserver")
    config = client.get("/config").json()
    assert fingerprint["reranker_model"] == config["reranker_model"]
    assert fingerprint["rerank_min_score"] == config["rerank_min_score"]
    assert fingerprint["server_version"] == client.get("/health").json()["version"]
    assert fingerprint["workspace"] == "default"

    run = {
        "k_values": [1],
        "question_count": 1,
        "fingerprint": fingerprint,
        "aggregate": {"filename": {"hit@1": 1.0}},
    }
    # Another host, same settings: comparable; another bar: not.
    elsewhere = {**run, "fingerprint": {**fingerprint, "server": "http://other"}}
    assert baseline_shape_problems(run, elsewhere) == []
    stricter = {**run, "fingerprint": {**fingerprint, "rerank_min_score": 0.5}}
    assert baseline_shape_problems(run, stricter)
