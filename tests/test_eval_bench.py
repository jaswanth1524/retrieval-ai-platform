"""The latency bench (eval/bench.py)."""

from __future__ import annotations

import json
import time
from pathlib import Path
from typing import Any

import httpx
import pytest

from eval import bench
from tests.helpers.bench import stream_transport


def test_bench_percentiles_and_sizes() -> None:
    assert bench.percentile([], 0.95) == 0.0
    assert bench.percentile([5.0, 1.0, 3.0], 0.5) == 3.0
    assert bench.percentile([float(n) for n in range(1, 101)], 0.95) == 95.0
    assert bench.summarize([1.0, 2.0, 3.0, 10.0]) == {"p50": 2.5, "p95": 10.0, "mean": 4.0}
    assert bench.parse_size("812.5MiB") == int(812.5 * 1024**2)
    assert bench.parse_size("1.5GiB") == int(1.5 * 1024**3)
    assert bench.parse_size("900kB") == 900_000


def test_bench_reads_questions_from_jsonl_and_json(tmp_path: Path) -> None:
    lines = tmp_path / "set.jsonl"
    lines.write_text('{"question": "a"}\n\n{"question": "b"}\n{"other": 1}\n', encoding="utf-8")
    assert bench.load_questions(lines, 0) == ["a", "b"]
    assert bench.load_questions(lines, 1) == ["a"]
    listed = tmp_path / "set.json"
    listed.write_text(json.dumps({"examples": [{"question": "c"}]}), encoding="utf-8")
    assert bench.load_questions(listed, 5) == ["c"]


def test_bench_reads_the_stream_timings() -> None:
    frames = [
        {"type": "stage", "stage": "searching"},
        {"type": "sources", "sources": []},
        {"type": "delta", "text": "Hi"},
        {"type": "done", "timings": {"rerank_ms": 12.5, "total_ms": 40}},
    ]
    body = "".join(f"data: {json.dumps(frame)}\n\n" for frame in frames)
    seen: list[dict[str, Any]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(json.loads(request.content))
        return httpx.Response(200, text=body, headers={"content-type": "text/event-stream"})

    with httpx.Client(base_url="http://docrag", transport=httpx.MockTransport(handler)) as client:
        timings = bench.ask(client, "How long?", {"llm_provider": "ollama"})

    assert seen == [{"question": "How long?", "use_cache": False, "llm_provider": "ollama"}]
    assert timings["rerank_ms"] == 12.5
    assert timings["total_ms"] == 40.0
    assert timings["client_first_token_ms"] >= 0
    assert timings["client_total_ms"] >= timings["client_first_token_ms"]


def test_bench_raises_on_an_error_frame() -> None:
    body = 'data: {"type": "error", "message": "Ollama is down"}\n\n'
    transport = httpx.MockTransport(lambda _request: httpx.Response(200, text=body))
    with httpx.Client(base_url="http://docrag", transport=transport) as client:
        with pytest.raises(RuntimeError, match="Ollama is down"):
            bench.ask(client, "q", {})


def test_bench_main_reports_stages_and_memory(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    dataset = tmp_path / "set.jsonl"
    dataset.write_text('{"question": "a"}\n{"question": "b"}\n', encoding="utf-8")
    seen: list[dict[str, Any]] = []
    real_client = httpx.Client
    monkeypatch.setattr(
        bench.httpx,
        "Client",
        lambda **kwargs: real_client(transport=stream_transport(seen), **kwargs),
    )
    readings = iter([100_000_000, 150_000_000, 120_000_000, 110_000_000] + [130_000_000] * 50)

    def fake_run(command: list[str], **_: Any) -> Any:
        class Done:
            stdout = f"{next(readings) // 1024}\n"

        assert command[:3] == ["ps", "-o", "rss="]
        return Done()

    monkeypatch.setattr(bench.subprocess, "run", fake_run)
    monkeypatch.setenv("DOCRAG_API_KEY", "secret")
    output = tmp_path / "out.json"

    code = bench.main(
        [
            str(dataset),
            "--server",
            "http://docrag",
            "--repeat",
            "2",
            "--pid",
            "42",
            "--provider",
            "openai",
            "--output",
            str(output),
        ]
    )

    assert code == 0
    result = json.loads(output.read_text(encoding="utf-8"))
    assert result["questions"] == 2 and result["repeat"] == 2 and result["provider"] == "openai"
    assert len(seen) == 4
    assert seen[0]["headers"]["x-api-key"] == "secret"
    assert seen[0]["body"]["llm_provider"] == "openai"
    assert result["stages"]["rerank_ms"]["p50"] == 102.5
    assert set(result["stages"]) >= {"total_ms", "client_first_token_ms", "client_total_ms"}
    assert result["memory"]["idle_mb"] == pytest.approx(100.0, abs=0.1)
    assert result["memory"]["peak_mb"] >= result["memory"]["idle_mb"]
    assert "after_mb" in result["memory"]
    assert '"stages"' in capsys.readouterr().out


def test_bench_refuses_an_empty_dataset(tmp_path: Path) -> None:
    dataset = tmp_path / "empty.jsonl"
    dataset.write_text("\n", encoding="utf-8")
    with pytest.raises(SystemExit, match="No questions"):
        bench.main([str(dataset)])


def test_bench_reads_docker_stats(monkeypatch: pytest.MonkeyPatch) -> None:
    def fake_run(command: list[str], **_: Any) -> Any:
        class Done:
            stdout = "812.5MiB / 4GiB\n"

        assert command[:2] == ["docker", "stats"] and command[-1] == "docrag-api-1"
        return Done()

    monkeypatch.setattr(bench.subprocess, "run", fake_run)
    read = bench.rss_reader(None, "docrag-api-1")
    assert read is not None and read() == int(812.5 * 1024**2)
    assert bench.rss_reader(None, None) is None
    assert bench.parse_size("1024") == 1024


def test_memory_sampler_keeps_the_peak_and_survives_errors() -> None:
    values = iter([5, 9, 7])

    def read() -> int:
        try:
            return next(values)
        except StopIteration:
            raise OSError("gone") from None

    with bench.MemorySampler(read, interval=0.001) as sampler:
        deadline = time.monotonic() + 2
        while sampler.peak < 9 and time.monotonic() < deadline:
            time.sleep(0.005)
    assert sampler.peak == 9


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
