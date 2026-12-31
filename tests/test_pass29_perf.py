"""Pass 29: latency and memory — sorted ingest batches, the Ollama preload, the bench."""

from __future__ import annotations

import json
import threading
import time
from collections.abc import Sequence
from pathlib import Path
from typing import Any

import httpx
import pytest
from qdrant_client import models

from api.documents import DocumentChunk
from api.embeddings import EmbeddedText
from api.ingestion import _contextual_embedding_text, _embed_all
from api.llm import preload_ollama_model
from api.model_health import ModelHealth
from api.startup.warmup import start_llm_preload
from eval import bench
from tests.factories import make_test_settings


class LengthEmbedder:
    """Embeds each text as [its length, 0, 0]; records each batch it was given."""

    def __init__(self) -> None:
        self.batches: list[list[str]] = []

    def embed_texts(self, texts: Sequence[str]) -> list[EmbeddedText]:
        self.batches.append(list(texts))
        return [
            EmbeddedText(
                dense=[float(len(text)), 0.0, 0.0],
                sparse=models.SparseVector(indices=[len(text)], values=[1.0]),
            )
            for text in texts
        ]


def chunk(index: int, words: int) -> DocumentChunk:
    return DocumentChunk(
        filename="guide.md",
        page=1,
        section="Intro",
        chunk_id=f"c{index}",
        text=" ".join(["word"] * words),
    )


def test_ingest_embeds_shortest_first_and_keeps_each_chunks_own_vector() -> None:
    settings = make_test_settings(ingest_batch_size=2, qdrant_dense_vector_size=3)
    chunks = [chunk(0, 50), chunk(1, 3), chunk(2, 20), chunk(3, 1), chunk(4, 9)]
    embedder = LengthEmbedder()
    progress: list[tuple[int, int]] = []

    stored = _embed_all(
        chunks, settings, embedder, None, lambda done, total: progress.append((done, total))
    )

    sent = [text for batch in embedder.batches for text in batch]
    assert [len(text) for text in sent] == sorted(len(text) for text in sent)
    assert [len(batch) for batch in embedder.batches] == [2, 2, 1]
    # Each chunk's vector is the one computed from its own text, in input order.
    for position, item in enumerate(chunks):
        assert stored[position].dense[0] == len(_contextual_embedding_text(item))
    assert progress == [(2, 5), (4, 5), (5, 5)]


def test_ingest_sorting_leaves_reused_vectors_in_place() -> None:
    from api.ingestion import _StoredEmbedding

    settings = make_test_settings(ingest_batch_size=8, qdrant_dense_vector_size=3)
    chunks = [chunk(0, 40), chunk(1, 2), chunk(2, 10)]
    kept = _StoredEmbedding.of(
        EmbeddedText(dense=[-1.0, 0.0, 0.0], sparse=models.SparseVector(indices=[0], values=[1.0]))
    )
    embedder = LengthEmbedder()

    stored = _embed_all(chunks, settings, embedder, None, None, reused={1: kept})

    assert embedder.batches == [
        [_contextual_embedding_text(chunks[2]), _contextual_embedding_text(chunks[0])]
    ]
    assert stored[1].dense[0] == -1.0
    assert stored[0].dense[0] == len(_contextual_embedding_text(chunks[0]))


def test_preload_asks_ollama_to_load_the_model_with_its_context_size() -> None:
    calls: list[dict[str, Any]] = []

    def post(url: str, **kwargs: Any) -> httpx.Response:
        calls.append({"url": url, **kwargs})
        return httpx.Response(200, request=httpx.Request("POST", url))

    settings = make_test_settings(
        llm_provider="ollama",
        llm_model="qwen2.5",
        ollama_base_url="http://ollama:11434/",
        ollama_keep_alive="45m",
        ollama_num_ctx=8192,
    )
    preload_ollama_model(settings, post=post)

    assert calls[0]["url"] == "http://ollama:11434/api/generate"
    assert calls[0]["json"] == {
        "model": "qwen2.5",
        "keep_alive": "45m",
        "options": {"num_ctx": 8192},
    }

    calls.clear()
    preload_ollama_model(make_test_settings(llm_provider="ollama", ollama_num_ctx=0), post=post)
    assert "options" not in calls[0]["json"]
    assert "prompt" not in calls[0]["json"]


def test_preload_raises_on_an_error_status() -> None:
    def post(url: str, **_: Any) -> httpx.Response:
        return httpx.Response(404, request=httpx.Request("POST", url))

    with pytest.raises(httpx.HTTPStatusError):
        preload_ollama_model(make_test_settings(llm_provider="ollama"), post=post)


def test_llm_preload_runs_in_the_background_and_never_degrades_readiness(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    release = threading.Event()

    def slow_failure(_settings: Any) -> None:
        release.wait(5)
        raise httpx.ConnectError("Ollama is still starting")

    monkeypatch.setattr("api.startup.warmup.preload_ollama_model", slow_failure)
    health = ModelHealth()
    thread = start_llm_preload(make_test_settings(llm_provider="ollama"), health)
    assert thread is not None and thread.is_alive()  # startup didn't wait
    release.set()
    thread.join(5)
    assert health.states() == {}  # only logged: nothing would ever clear a "failed"
    assert health.degraded() is False

    monkeypatch.setattr("api.startup.warmup.preload_ollama_model", lambda _settings: None)
    thread = start_llm_preload(make_test_settings(llm_provider="ollama"), health)
    assert thread is not None
    thread.join(5)
    assert health.states() == {"llm": "ok"}


def test_llm_preload_is_ollama_only(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        "api.startup.warmup.preload_ollama_model", lambda _settings: pytest.fail("called")
    )
    assert start_llm_preload(make_test_settings(llm_provider="openai")) is None


def test_warmup_llm_defaults_on() -> None:
    from api.settings import AppSettings

    assert AppSettings(_env_file=None).warmup_llm is True  # type: ignore[call-arg]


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


class FakeCrossEncoder:
    built = 0

    def __init__(self, **_: Any) -> None:
        FakeCrossEncoder.built += 1

    def rerank(self, query: str, documents: Any, batch_size: int = 8, **_: Any) -> list[float]:
        return [float(len(document)) for document in documents]


def fake_reranker(monkeypatch: pytest.MonkeyPatch, **settings: Any) -> Any:
    from api.reranking import LocalCrossEncoderReranker

    monkeypatch.setattr("api.reranking.TextCrossEncoder", FakeCrossEncoder)
    monkeypatch.setattr("api.reranking.colocate", lambda _model: None)
    FakeCrossEncoder.built = 0
    return LocalCrossEncoderReranker(
        make_test_settings(rerank_cache_size=0, reranker_onnx_file="", **settings)
    )


def test_idle_reranker_is_dropped_and_loaded_again(monkeypatch: pytest.MonkeyPatch) -> None:
    reranker = fake_reranker(monkeypatch)
    first = reranker.model
    assert reranker.loaded is False
    assert reranker.unload_if_idle(0) is False  # never loaded: nothing to drop

    assert reranker.score("q", ["ab", "a"]) == [2.0, 1.0]
    assert reranker.loaded is True
    assert reranker.unload_if_idle(3600) is False  # used just now

    assert reranker.unload_if_idle(0) is True
    assert reranker.loaded is False
    assert reranker.model is not first
    assert FakeCrossEncoder.built == 2
    assert reranker.score("q", ["abc"]) == [3.0]  # the new instance scores
    assert reranker.loaded is True


def test_a_model_handed_in_is_never_dropped() -> None:
    from api.reranking import LocalCrossEncoderReranker

    model = FakeCrossEncoder()
    reranker = LocalCrossEncoderReranker(make_test_settings(rerank_cache_size=0), model=model)
    reranker.score("q", ["a"])
    assert reranker.unload_if_idle(0) is False
    assert reranker.model is model


def test_idle_thread_unloads_on_its_own(monkeypatch: pytest.MonkeyPatch) -> None:
    import time as real_time

    monkeypatch.setattr("api.reranking.IDLE_CHECK_MIN_SECONDS", 0.005)
    reranker = fake_reranker(monkeypatch, reranker_idle_unload_seconds=0.02)
    try:
        reranker.score("q", ["a"])
        deadline = real_time.monotonic() + 5
        while reranker.loaded and real_time.monotonic() < deadline:
            real_time.sleep(0.01)
        assert reranker.loaded is False
    finally:
        reranker.close()


def test_idle_unload_matches_the_llms_half_hour_by_default() -> None:
    from api.settings import AppSettings

    settings = AppSettings(_env_file=None)  # type: ignore[call-arg]
    assert settings.reranker_idle_unload_seconds == 1800
    assert settings.ollama_keep_alive == "30m"


def test_release_free_memory_only_on_linux(monkeypatch: pytest.MonkeyPatch) -> None:
    from api import reranking

    monkeypatch.setattr(reranking.sys, "platform", "darwin")
    assert reranking.release_free_memory() is False

    trimmed: list[int] = []

    class Libc:
        def malloc_trim(self, pad: int) -> int:
            trimmed.append(pad)
            return 1

    monkeypatch.setattr(reranking.sys, "platform", "linux")
    monkeypatch.setattr(reranking.ctypes, "CDLL", lambda _name: Libc())
    assert reranking.release_free_memory() is True
    assert trimmed == [0]

    def missing(_name: str) -> Any:
        raise OSError("no glibc (musl)")

    monkeypatch.setattr(reranking.ctypes, "CDLL", missing)
    assert reranking.release_free_memory() is False


def test_vectors_on_disk_is_sent_only_when_asked() -> None:
    from api.qdrant_schema import dense_vectors_config

    plain = make_test_settings()
    assert dense_vectors_config(plain)[plain.qdrant_dense_vector_name].on_disk is None
    on_disk = make_test_settings(qdrant_vectors_on_disk=True)
    assert dense_vectors_config(on_disk)[on_disk.qdrant_dense_vector_name].on_disk is True


def test_vectors_on_disk_is_applied_in_place_only_when_it_differs() -> None:
    from unittest.mock import MagicMock

    from api.qdrant_schema import ensure_vectors_on_disk

    def info(on_disk: bool | None, settings: Any) -> MagicMock:
        collection = MagicMock()
        collection.config.params.vectors = {
            settings.qdrant_dense_vector_name: models.VectorParams(
                size=3, distance=models.Distance.COSINE, on_disk=on_disk
            )
        }
        return collection

    wanted = make_test_settings(qdrant_vectors_on_disk=True)
    plain = make_test_settings()
    client = MagicMock()
    ensure_vectors_on_disk(client, wanted, info(True, wanted))
    ensure_vectors_on_disk(client, plain, info(None, plain))
    ensure_vectors_on_disk(client, plain, info(False, plain))
    client.update_collection.assert_not_called()

    ensure_vectors_on_disk(client, wanted, info(None, wanted))
    sent = client.update_collection.call_args.kwargs["vectors_config"]
    assert sent[wanted.qdrant_dense_vector_name].on_disk is True

    ensure_vectors_on_disk(client, plain, info(True, plain))
    sent = client.update_collection.call_args.kwargs["vectors_config"]
    assert sent[plain.qdrant_dense_vector_name].on_disk is False


def stream_transport(seen: list[dict[str, Any]]) -> httpx.MockTransport:
    def handler(request: httpx.Request) -> httpx.Response:
        seen.append({"headers": dict(request.headers), "body": json.loads(request.content)})
        frames = [
            {"type": "delta", "text": "Hi"},
            {"type": "done", "timings": {"rerank_ms": 100 + len(seen), "total_ms": 300}},
        ]
        body = "".join(f"data: {json.dumps(frame)}\n\n" for frame in frames)
        return httpx.Response(200, text=body)

    return httpx.MockTransport(handler)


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


def test_share_ids_never_start_with_a_dash(monkeypatch: pytest.MonkeyPatch) -> None:
    """`docrag shares show <id>` read an id starting with "-" as an option (a CI flake)."""

    from api import shares

    tokens = iter(["-starts-with-dash", "_fine-token"])
    monkeypatch.setattr(shares.secrets, "token_urlsafe", lambda _n: next(tokens))
    assert shares.new_share_id() == "_fine-token"


def test_unload_builds_the_fresh_model_outside_the_lock(monkeypatch: pytest.MonkeyPatch) -> None:
    reranker = fake_reranker(monkeypatch)
    reranker.score("q", ["a"])
    held: list[bool] = []
    build = reranker._build

    def watched_build() -> Any:
        held.append(reranker._model_lock.locked())
        return build()

    reranker._build = watched_build
    assert reranker.unload_if_idle(0) is True
    assert held == [False]


def test_unload_keeps_the_model_when_asked_again_while_building(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    reranker = fake_reranker(monkeypatch)
    reranker.score("q", ["a"])
    loaded = reranker.model
    build = reranker._build

    def build_while_a_question_arrives() -> Any:
        fresh = build()
        reranker.score("another", ["bb"])  # used just now
        return fresh

    reranker._build = build_while_a_question_arrives
    reranker._last_used -= 10  # idle for 10 s as far as the first check can tell
    assert reranker.unload_if_idle(5) is False
    assert reranker.model is loaded and reranker.loaded is True
