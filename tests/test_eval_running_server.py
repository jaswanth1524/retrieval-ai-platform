"""The eval harness against a running server."""

from __future__ import annotations

import json
from collections.abc import Iterator
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import httpx
import pytest
from fastapi.testclient import TestClient

from cli.client import DocragClient
from eval.harness import RetrievalExample, partial_path, run_answer_eval
from eval.harness import main as harness_main
from tests.factories import make_test_settings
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


@pytest.fixture
def cached_client() -> Iterator[TestClient]:
    yield from settings_client(answer_cache_size=16)


def test_a_server_run_records_what_the_server_reports(cached_client: TestClient) -> None:
    from cli.client import DocragClient
    from eval.harness import server_fingerprint
    from eval.metrics import baseline_shape_problems

    docrag = DocragClient("http://testserver", None, http=cached_client, sleep=lambda _: None)
    fingerprint = server_fingerprint(docrag, "http://testserver")
    config = cached_client.get("/config").json()
    assert fingerprint["reranker_model"] == config["reranker_model"]
    assert fingerprint["rerank_min_score"] == config["rerank_min_score"]
    assert fingerprint["server_version"] == cached_client.get("/health").json()["version"]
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


def test_the_eval_harness_never_falls_back_to_another_servers_key(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from eval import harness

    monkeypatch.setenv("DOCRAG_API_KEY", "production-key")
    monkeypatch.delenv("STAGING_KEY", raising=False)
    sent: list[str | None] = []

    class Recorder(DocragClient):
        def __init__(self, url: str, key: str | None = None) -> None:
            def handler(request: httpx.Request) -> httpx.Response:
                sent.append(request.headers.get("X-API-Key"))
                return httpx.Response(200, json={"queries": []})

            super().__init__(url, key, transport=httpx.MockTransport(handler))

    monkeypatch.setattr("cli.client.DocragClient", Recorder)
    harness.main(
        [
            "from-queries",
            "--server",
            "http://staging",
            "--key-env",
            "STAGING_KEY",
            "--output",
            str(tmp_path / "out.jsonl"),
        ]
    )

    assert sent and set(sent) == {None}


def test_a_dataset_that_is_not_there_is_an_error_line(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    assert harness_main(["validate", str(tmp_path / "missing.jsonl")]) == 2
    assert "missing.jsonl" in capsys.readouterr().err


def _collaborators(model: str) -> Any:
    class Broken:
        def __getattr__(self, name: str) -> Any:
            raise RuntimeError("not reached")

    return SimpleNamespace(
        settings=make_test_settings(llm_model=model),
        repository=Broken(),
        embedding_provider=Broken(),
        reranker=Broken(),
        generator=Broken(),
    )


def test_a_resumed_run_refuses_another_models_answers(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    output = tmp_path / "answers.json"
    examples = [RetrievalExample("q", None, frozenset({"a.md"}), frozenset())]
    run_answer_eval(examples, _collaborators("llama3.1:8b"), output)
    first = json.loads(output.read_text())["examples"][0]
    kept = json.dumps({"index": 0, "row": {**first, "error": None, "answer": "from llama"}})
    fingerprint = {"fingerprint": {"llm_model": "ollama_chat/llama3.1:8b"}}
    partial_path(output).write_text(json.dumps(fingerprint) + "\n" + kept + "\n")

    assert run_answer_eval(examples, _collaborators("qwen2.5"), output, resume=True) == 2
    assert "llm_model: ollama_chat/llama3.1:8b (now ollama_chat/qwen2.5)" in capsys.readouterr().err

    run_answer_eval(examples, _collaborators("llama3.1:8b"), output, resume=True)
    assert "resuming: 1 of 1" in capsys.readouterr().out


def test_an_arm_is_refused_for_a_server(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    dataset = tmp_path / "set.jsonl"
    dataset.write_text('{"question": "q", "relevant_filenames": ["a.md"]}\n')
    argv = ["retrieval", str(dataset), "--server", "http://127.0.0.1:9", "--arm", "dense"]

    assert harness_main(argv) == 2
    assert "--arm" in capsys.readouterr().err
