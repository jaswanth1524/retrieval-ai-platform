"""Pass 30: archived-document penalty, dense blend when the reranker is unsure, eval tools."""

from __future__ import annotations

import subprocess
from collections.abc import Sequence
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from qdrant_client import QdrantClient

from api.answer_cache import answer_cache_key
from api.passage_selection import looks_archived, recency_ordered, without_recency_for_the_past
from api.pipeline import IngestService, RagPipeline
from api.repository import VectorRepository
from api.reranking import RerankedChunk, RerankOutcome, blended_when_unsure
from eval import distractors
from eval.harness import build_parser
from tests.factories import in_memory_qdrant, make_test_settings
from tests.test_pipeline import FakeGenerator, StaticEmbeddingProvider, make_embedding


def _chunk(point_id: str, score: float, filename: str = "a.md", **extra: Any) -> RerankedChunk:
    return RerankedChunk(
        point_id=point_id,
        filename=filename,
        page=1,
        section="S",
        chunk_id=point_id,
        text=point_id,
        retrieval_score=0.5,
        rerank_score=score,
        **extra,
    )


@pytest.mark.parametrize(
    ("name", "archived"),
    [
        ("travel_policy_2019_archived.md", True),
        ("Fees-OLD.pdf", True),
        ("handbook (superseded).docx", True),
        ("deprecated/api.md", True),
        ("legacy_setup.txt", True),
        ("household.md", False),
        ("golden_rules.md", False),
        ("archives_index.md", False),
        ("travel_policy.md", False),
    ],
)
def test_a_name_says_its_document_was_replaced_only_as_a_word(name: str, archived: bool) -> None:
    assert looks_archived(name) is archived


def test_archived_passages_go_after_the_others_only_when_asked() -> None:
    old = _chunk("old", 0.8, "fees_2019_archived.md")
    new = _chunk("new", 0.7, "fees_2026.md")
    assert recency_ordered([old, new], 0.0) == [old, new]
    assert recency_ordered([old, new], 0.0, 0.3) == [new, old]
    # Under the score gap, the order stays.
    assert recency_ordered([old, new], 0.0, 0.05) == [old, new]
    # Nothing archived: unchanged.
    plain = _chunk("plain", 0.9)
    assert recency_ordered([plain, new], 0.0, 0.3) == [plain, new]


def test_the_penalty_and_the_boost_add_up() -> None:
    year = 365 * 24 * 3600.0
    old = _chunk("old", 0.8, "fees_archived.md", uploaded_at=10 * year)
    older = _chunk("older", 0.75, "fees.md", uploaded_at=9 * year)
    # The boost alone keeps the archived (newer) one first; the penalty moves it back.
    assert recency_ordered([old, older], 0.1) == [old, older]
    assert recency_ordered([old, older], 0.1, 0.3) == [older, old]


def test_a_question_about_the_past_keeps_archived_documents_where_they_scored() -> None:
    settings = make_test_settings(archived_document_penalty=0.3)
    assert without_recency_for_the_past(settings, "How much is membership?") is settings
    for question in ("What did it cost in 2019?", "the old fee schedule"):
        past = without_recency_for_the_past(settings, question)
        assert past.archived_document_penalty == 0.0
        assert past.recency_boost_weight == 0.0


def test_new_settings_default_on_and_change_the_answer_key() -> None:
    settings = make_test_settings()
    # On since pass 30 (owner-approved, measured).
    assert settings.archived_document_penalty == 0.3
    assert settings.rerank_dense_blend == 0.5
    plain = answer_cache_key("q", settings, None)
    for change in (
        {"archived_document_penalty": 0.0},
        {"rerank_dense_blend": 0.0},
        {"rerank_dense_blend_below": 0.4},
    ):
        assert answer_cache_key("q", make_test_settings(**change), None) != plain, change


def _outcome(*scores: float) -> RerankOutcome:
    scored = [_chunk(f"p{index}", score) for index, score in enumerate(scores)]
    return RerankOutcome(scored=scored, kept=[c for c in scored if c.rerank_score >= 0.15][:8])


def test_the_dense_blend_is_off_or_idle_when_the_reranker_is_sure() -> None:
    outcome = _outcome(0.1, 0.05, 0.04)
    reversed_ranks = {"p0": 3, "p1": 2, "p2": 1}
    off = make_test_settings(rerank_dense_blend=0.0)
    assert blended_when_unsure(outcome, reversed_ranks, off) is outcome
    sure = _outcome(0.9, 0.05, 0.04)
    settings = make_test_settings(rerank_dense_blend=0.5)
    assert blended_when_unsure(sure, reversed_ranks, settings) is sure
    assert blended_when_unsure(outcome, {}, settings) is outcome


def test_an_unsure_reranker_is_blended_with_the_dense_order() -> None:
    outcome = _outcome(0.1, 0.05, 0.04)
    settings = make_test_settings(rerank_dense_blend=0.5, rerank_min_score=0.15)
    blended = blended_when_unsure(outcome, {"p0": 9, "p1": 5, "p2": 1}, settings)
    assert [c.point_id for c in blended.scored] == ["p2", "p1", "p0"]
    # Scores are untouched; none clears the floor, so nothing is kept (the fallback
    # then takes the first of `scored`, now the blended order).
    assert [c.rerank_score for c in blended.scored] == [0.04, 0.05, 0.1]
    assert blended.kept == []
    # A small weight leaves the cross-encoder's order.
    lighter = settings.model_copy(update={"rerank_dense_blend": 0.05})
    light = blended_when_unsure(outcome, {"p0": 9, "p1": 5, "p2": 1}, lighter)
    assert [c.point_id for c in light.scored] == ["p0", "p1", "p2"]


def test_a_candidate_the_dense_search_missed_ranks_after_the_ones_it_found() -> None:
    outcome = _outcome(0.2, 0.18, 0.16)
    settings = make_test_settings(rerank_dense_blend=0.9, rerank_min_score=0.17, rerank_top_k=1)
    blended = blended_when_unsure(outcome, {"p1": 1, "p2": 2}, settings)
    assert [c.point_id for c in blended.scored] == ["p1", "p2", "p0"]
    # Kept: the floor and top-K over the new order.
    assert [c.point_id for c in blended.kept] == ["p1"]


class _UnsureReranker:
    def score(self, query: str, documents: Sequence[str]) -> list[float]:
        return [-3.0 for _ in documents]


class _RecordingRepository:
    def __init__(self, inner: VectorRepository) -> None:
        self.inner = inner
        self.seen: list[tuple[bool, bool]] = []
        self.rank_reads = 0

    def ensure_ready(self, settings: Any) -> None:
        self.inner.ensure_ready(settings)

    def record_leg_ranks(self, *args: Any) -> None:
        self.rank_reads += 1
        self.inner.record_leg_ranks(*args)

    def hybrid_search(self, settings: Any, embedding: Any, *args: Any, **kwargs: Any) -> Any:
        self.seen.append((bool(settings.trace_leg_ranks), "leg_ranks" in kwargs))
        return self.inner.hybrid_search(settings, embedding, *args, **kwargs)

    def fetch_neighbors(self, settings: Any, filename: str, ordinals: Any) -> Any:
        return self.inner.fetch_neighbors(settings, filename, ordinals)


class _SureReranker:
    def score(self, query: str, documents: Sequence[str]) -> list[float]:
        return [5.0 for _ in documents]


@pytest.mark.parametrize(
    ("blend", "reranker", "reads"),
    [(0.0, _UnsureReranker(), 0), (0.5, _UnsureReranker(), 1), (0.5, _SureReranker(), 0)],
)
def test_the_blend_reads_the_legs_ranks_only_when_the_reranker_is_unsure(
    blend: float, reranker: Any, reads: int
) -> None:
    # Pass 33: the dense ranks were read with one more Qdrant query on every search;
    # they change the order only under RERANK_DENSE_BLEND_BELOW, so that is when.
    settings = make_test_settings(
        **in_memory_qdrant("pass30_blend"),
        chunk_size_tokens=20,
        chunk_overlap_tokens=0,
        rerank_dense_blend=blend,
    )
    inner = VectorRepository(QdrantClient(":memory:"))
    IngestService(inner, StaticEmbeddingProvider([make_embedding(1.0)]), settings).ingest(
        "guide.txt", b"Intro\nalpha beta"
    )
    repository = _RecordingRepository(inner)
    pipeline = RagPipeline(
        repository=repository,  # type: ignore[arg-type]
        embedding_provider=StaticEmbeddingProvider([make_embedding(1.0)]),
        reranker=reranker,
        generator=FakeGenerator("unused"),
        settings=settings,
    )
    phase = pipeline.retrieve("alpha", for_generation=False)
    assert phase.scored_chunks
    assert repository.seen == [(False, blend > 0)]
    assert repository.rank_reads == reads
    if reads:
        assert phase.leg_ranks  # the blend had the dense ranks to work with
    assert settings.trace_leg_ranks is False  # the shared settings are never changed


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
    from tests.test_pass29_perf import stream_transport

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
