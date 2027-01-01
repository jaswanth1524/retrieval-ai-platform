"""Pass 30: archived-document penalty, dense blend when the reranker is unsure, eval tools."""

from __future__ import annotations

import subprocess
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from eval import distractors
from eval.harness import build_parser
from tests.factories import make_test_settings


def test_the_harness_ingests_several_directories_into_one_collection(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    from eval import harness

    seen: list[Path] = []
    monkeypatch.setattr(harness, "ingest_directory", lambda d, s: seen.append(d) or 0)
    monkeypatch.setattr(harness, "get_settings", lambda: make_test_settings())
    first, second = tmp_path / "a", tmp_path / "b"
    assert harness.main(["ingest", str(first), str(second)]) == 0
    assert seen == [first, second]
    monkeypatch.setattr(harness, "ingest_directory", lambda d, s: 2)
    assert harness.main(["ingest", str(first), str(second)]) == 2
    assert build_parser().parse_args(["ingest", "x"]).directory == [Path("x")]


def test_the_harness_parses_in_its_own_process(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """A child per document imported the whole harness again: 1.5 s each."""

    from eval import harness

    class Service:
        def __init__(self, _repository: object, _embedder: object, settings: Any, *_: Any) -> None:
            timeouts.append(settings.parse_timeout_seconds)

        def ingest(self, filename: str, _content: bytes, **_: Any) -> Any:
            return SimpleNamespace(filename=filename, chunks_ingested=1)

    timeouts: list[float] = []
    monkeypatch.setattr("api.pipeline.IngestService", Service)
    monkeypatch.setattr("api.embeddings.LocalEmbeddingProvider", lambda _settings: None)
    monkeypatch.setattr("api.qdrant_schema.make_qdrant_client", lambda _settings: None)
    monkeypatch.setattr("api.chunking.make_token_counter", lambda _model: None)
    (tmp_path / "a.md").write_text("# A")
    settings = make_test_settings(parse_timeout_seconds=300)
    assert harness.ingest_directory(tmp_path, settings) == 0
    assert timeouts == [0] and settings.parse_timeout_seconds == 300


def test_distractors_are_read_from_git_at_the_pinned_commit(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    calls: list[str] = []

    def fake_run(command: list[str], **_: Any) -> Any:
        calls.append(command[-1])
        return subprocess.CompletedProcess(command, 0, stdout=b"# doc\n", stderr=b"")

    monkeypatch.setattr(distractors.subprocess, "run", fake_run)
    assert distractors.main([str(tmp_path)]) == 0
    assert calls == [f"{distractors.REF}:{path}" for path in distractors.FILES]
    assert sorted(p.name for p in tmp_path.iterdir()) == sorted(distractors.FILES.values())

    def failing(command: list[str], **_: Any) -> Any:
        raise subprocess.CalledProcessError(128, command, stderr=b"fatal: bad object")

    monkeypatch.setattr(distractors.subprocess, "run", failing)
    assert distractors.main([str(tmp_path), "--ref", "deadbeef"]) == 2


def test_the_bench_asks_several_questions_at_once(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import threading

    import httpx

    from eval import bench
    from tests.helpers.bench import stream_transport

    dataset = tmp_path / "set.jsonl"
    dataset.write_text("".join(f'{{"question": "q{n}"}}\n' for n in range(4)), encoding="utf-8")
    seen: list[dict[str, Any]] = []
    together = threading.Barrier(2, timeout=5)
    inner = stream_transport(seen)

    def handler(request: httpx.Request) -> httpx.Response:
        together.wait()  # only passes when two questions are in flight at once
        return inner.handle_request(request)

    real_client = httpx.Client
    monkeypatch.setattr(
        bench.httpx,
        "Client",
        lambda **kwargs: real_client(transport=httpx.MockTransport(handler), **kwargs),
    )
    output = tmp_path / "out.json"
    code = bench.main(
        [str(dataset), "--server", "http://docrag", "--concurrency", "2", "--output", str(output)]
    )
    assert code == 0
    import json

    result = json.loads(output.read_text(encoding="utf-8"))
    assert result["concurrency"] == 2 and result["wall_seconds"] >= 0
    assert len(seen) == 4
