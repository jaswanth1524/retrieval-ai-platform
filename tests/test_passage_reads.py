"""Passages are read from the index together and once, and widened as the prompt had them."""

from __future__ import annotations

from collections.abc import Iterator, Sequence
from datetime import datetime
from types import SimpleNamespace
from typing import Any

import pytest
from fastapi.testclient import TestClient
from qdrant_client import QdrantClient

from api.context_expansion import expand_with_neighbors
from api.dependencies import clear_dependency_caches, get_generator
from api.pipeline import IngestService, RagPipeline
from api.repository import VectorRepository
from api.reranking import RerankedChunk
from api.verify import VERIFY_PASSAGES, Widener, check_sentence
from tests.helpers.answers import CutOff
from tests.helpers.files import dated_docx
from tests.routes_http.support import hermetic_app, upload_and_wait
from tests.routes_http.support import make_settings as route_settings
from tests.test_pipeline import (
    StaticEmbeddingProvider,
    WordTokenCounter,
    make_embedding,
    make_settings,
    search_and_rerank,
)


def test_a_question_with_no_neighbour_text_is_not_checked_against_neighbours() -> None:
    from api.pipeline import AnswerOverrides
    from api.pipeline_core import PipelineCore

    pipeline = PipelineCore.__new__(PipelineCore)
    from tests.factories import make_test_settings

    pipeline._settings = make_test_settings(context_neighbor_radius=1)
    assert pipeline.widener(AnswerOverrides(passages_only=True)) is None
    assert pipeline.widener(AnswerOverrides()) is not None


_DOC = (
    b"Leave\nStaff take annual leave by asking their manager in writing first. "
    b"Requests go through the portal and are answered within a week by the team. "
    b"The allowance is 42 days for every member of staff after the first year."
)


class _Each(StaticEmbeddingProvider):
    def embed_texts(self, texts: Sequence[str]) -> list[Any]:
        return [make_embedding(1.0) for _ in texts]


def _leave_corpus() -> tuple[Any, VectorRepository, list[dict[str, object]]]:
    settings = make_settings(chunk_size_tokens=20, chunk_overlap_tokens=0)
    repository = VectorRepository(QdrantClient(":memory:"))
    IngestService(repository, _Each([]), settings).ingest("leave.txt", _DOC)
    payloads = repository.chunks_for_filename(settings, "leave.txt")
    assert len(payloads) >= 3
    return settings, repository, payloads


def _chunk(payload: dict[str, object]) -> RerankedChunk:
    return RerankedChunk(
        point_id=str(payload["chunk_id"]),
        filename="leave.txt",
        page=1,
        section="Leave",
        chunk_id=str(payload["chunk_id"]),
        text=str(payload["text"]),
        retrieval_score=1.0,
        rerank_score=1.0,
        chunk_ordinal=int(payload["chunk_ordinal"]),  # type: ignore[call-overload]
    )


def test_a_continued_answer_is_widened_only_within_its_first_narrowing() -> None:
    # The checks over a continued answer read each passage with the neighbour text its
    # first prompt had; widening outside that question's narrowing let a neighbour the
    # prompt never saw back a number.
    from api.answer_stream import _with_neighbour_text
    from api.citations import unsupported_numbers

    settings, repository, payloads = _leave_corpus()
    holder = next(i for i, p in enumerate(payloads) if "42" in str(p["text"]))
    chunk = _chunk(payloads[holder - 1])
    answer = "The allowance is 42 days [1]."
    candidate = SimpleNamespace(point_id=chunk.point_id, neighbor_expanded=True)
    left_out = {"exclude_chunk_ids": [str(payloads[holder]["chunk_id"])]}

    def trace(narrowing: dict[str, Any] | None) -> Any:
        return SimpleNamespace(candidates=[candidate], config=SimpleNamespace(narrowing=narrowing))

    widened = _with_neighbour_text([chunk], trace(None), repository, settings)
    assert unsupported_numbers(answer, widened) == 0
    narrowed = _with_neighbour_text([chunk], trace(left_out), repository, settings)
    assert "42" not in (narrowed[0].expanded_text or narrowed[0].text)
    assert unsupported_numbers(answer, narrowed) == 1


def test_cited_passages_are_read_in_one_query_per_workspace() -> None:
    from api.citations import SourceCitation
    from api.pipeline import RagPipeline
    from tests.test_pipeline import FakeGenerator

    settings, repository, payloads = _leave_corpus()
    calls: list[str] = []

    class _Counting(VectorRepository):
        def chunks_for_filename(self, *args: Any, **kwargs: Any) -> Any:
            calls.append("per document")
            return super().chunks_for_filename(*args, **kwargs)

        def passages_by_chunk_id(self, *args: Any, **kwargs: Any) -> Any:
            calls.append("batched")
            return super().passages_by_chunk_id(*args, **kwargs)

    counting = _Counting(repository._client)
    pipeline = RagPipeline(
        repository=counting,
        embedding_provider=_Each([]),
        reranker=SimpleNamespace(score=lambda q, d: [1.0 for _ in d]),  # type: ignore[arg-type]
        generator=FakeGenerator("unused"),
        settings=settings,
    )
    sources = [
        SourceCitation(
            source_number=n + 1,
            filename="leave.txt",
            page=1,
            section="Leave",
            chunk_id=str(payload["chunk_id"]),
            text=str(payload["text"])[:20],
        )
        for n, payload in enumerate(payloads[:3])
    ]
    found = pipeline.cited_passages(sources)
    assert calls == ["batched"]
    assert set(found) == {source.chunk_id for source in sources}
    whole = found[sources[0].chunk_id]
    assert whole.text == payloads[0]["text"]
    assert whole.chunk_ordinal == payloads[0]["chunk_ordinal"]


def test_the_self_check_reads_this_requests_prompt_passages_from_memory() -> None:
    from dataclasses import replace as replaced

    from api.citations import SourceCitation
    from api.pipeline import RagPipeline
    from tests.test_pipeline import FakeGenerator

    settings, repository, payloads = _leave_corpus()
    calls: list[str] = []

    class _Counting(VectorRepository):
        def passages_by_chunk_id(self, *args: Any, **kwargs: Any) -> Any:
            calls.append("read")
            return super().passages_by_chunk_id(*args, **kwargs)

        def fetch_neighbors(self, *args: Any, **kwargs: Any) -> Any:
            calls.append("neighbours")
            return super().fetch_neighbors(*args, **kwargs)

    pipeline = RagPipeline(
        repository=_Counting(repository._client),
        embedding_provider=_Each([]),
        reranker=SimpleNamespace(score=lambda q, d: [1.0 for _ in d]),  # type: ignore[arg-type]
        generator=FakeGenerator("unused"),
        settings=settings,
    )
    prompt = [
        replaced(_chunk(payloads[0]), expanded_text="WIDE " + str(payloads[0]["text"])),
        _chunk(payloads[1]),
    ]
    pipeline._remember_prompt_passages(prompt)
    sources = [
        SourceCitation(
            source_number=n + 1,
            filename="leave.txt",
            page=1,
            section="Leave",
            chunk_id=chunk.chunk_id,
            text=chunk.text[:20],
        )
        for n, chunk in enumerate(prompt)
    ]
    found = pipeline.cited_passages(sources)
    assert set(found) == {chunk.chunk_id for chunk in prompt}
    # The prompt's own text: widened for the one it widened, alone for the other.
    assert pipeline.neighbour_text(prompt[0]).startswith("WIDE ")
    assert pipeline.neighbour_text(prompt[1]) == prompt[1].text
    assert calls == []


def test_recheck_reads_every_documents_passages_at_once() -> None:
    from api.pipeline import RagPipeline
    from tests.test_pipeline import FakeGenerator

    settings, repository, payloads = _leave_corpus()
    reads: list[str] = []

    class _Counting(VectorRepository):
        def passages_by_chunk_id(self, *args: Any, **kwargs: Any) -> Any:
            reads.append("batched")
            return super().passages_by_chunk_id(*args, **kwargs)

        def chunks_for_filename(self, *args: Any, **kwargs: Any) -> Any:
            reads.append("per document")
            return super().chunks_for_filename(*args, **kwargs)

    pipeline = RagPipeline(
        repository=_Counting(repository._client),
        embedding_provider=_Each([]),
        reranker=SimpleNamespace(score=lambda q, d: [1.0 for _ in d]),  # type: ignore[arg-type]
        generator=FakeGenerator("unused"),
        settings=settings,
    )
    first = str(payloads[0]["chunk_id"])
    now = pipeline.passages_now_of({"leave.txt": [first, "gone"], "missing.txt": ["x"]})
    assert reads == ["batched"]
    indexed, found = now["leave.txt"]
    assert indexed and set(found) == {first} and found[first].text == payloads[0]["text"]
    assert now["missing.txt"] == (False, {})


def test_widening_separately_matches_widening_each_alone() -> None:
    settings, repository, payloads = _leave_corpus()
    chunks = [_chunk(payload) for payload in payloads]
    alone = [
        expand_with_neighbors([chunk], repository, settings)[0].expanded_text for chunk in chunks
    ]
    together = [
        chunk.expanded_text
        for chunk in expand_with_neighbors(chunks, repository, settings, separately=True)
    ]
    assert together == alone
    # The prompt's own way leaves out a neighbour that is another chunk's: different.
    assert [c.expanded_text for c in expand_with_neighbors(chunks, repository, settings)] != alone


def _pipeline(settings: Any, repository: Any) -> RagPipeline:
    from tests.test_pipeline import StaticEmbeddingProvider, make_embedding

    return RagPipeline(
        repository=repository,
        embedding_provider=StaticEmbeddingProvider([make_embedding(1.0)]),
        reranker=SimpleNamespace(),  # type: ignore[arg-type]
        generator=SimpleNamespace(),  # type: ignore[arg-type]
        settings=settings,
    )


def test_neighbour_texts_read_together_equal_each_read_alone(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from dataclasses import replace

    settings, repository, payloads = _leave_corpus()
    pipeline = _pipeline(settings, repository)
    # As an answer's sources give them: no position.
    chunks = [replace(_chunk(payload), chunk_ordinal=None) for payload in payloads]
    alone = [pipeline.neighbour_text(chunk) for chunk in chunks]
    fetches: list[str] = []
    reads: list[int] = []
    real_fetch, real_read = repository.fetch_neighbors, repository.passages_by_chunk_id
    monkeypatch.setattr(
        repository,
        "fetch_neighbors",
        lambda s, f, o: fetches.append(f) or real_fetch(s, f, o),
    )
    monkeypatch.setattr(
        repository,
        "passages_by_chunk_id",
        lambda s, ids: reads.append(len(ids)) or real_read(s, ids),
    )
    assert pipeline.neighbour_texts(chunks) == alone
    assert fetches == ["leave.txt"] and reads == [len(chunks)]


def test_a_check_widens_the_passages_it_needs_in_one_read() -> None:
    settings, repository, payloads = _leave_corpus()
    chunks = [_chunk(payload) for payload in payloads]
    one_by_one: list[str] = []
    together: list[int] = []
    widen = Widener(
        lambda chunk: one_by_one.append(chunk.chunk_id) or chunk.text,
        lambda many: together.append(len(many)) or [chunk.text for chunk in many],
    )
    check_sentence("Requests are answered by the finance office.", lambda _: chunks, widen)
    assert together == [min(len(chunks), VERIFY_PASSAGES)] and one_by_one == []


def test_a_limited_document_read_stops_scrolling() -> None:
    settings, repository, payloads = _leave_corpus()
    limited = repository.chunks_for_filename(settings, "leave.txt", limit=2)
    assert len(limited) == 2 and len(payloads) > 2


def test_clipping_a_neighbour_never_cuts_the_passage_itself() -> None:
    settings = make_settings(
        context_neighbor_radius=1,
        chunk_size_tokens=12,
        chunk_overlap_tokens=6,
        context_neighbor_max_chars=9,
    )
    repository = VectorRepository(QdrantClient(":memory:"))
    IngestService(
        repository,
        StaticEmbeddingProvider([make_embedding(1.0) for _ in range(4)]),
        settings,
        token_counter=WordTokenCounter(),
    ).ingest(
        "guide.md",
        b"# N\nOne two three four. Five sixteen seventeen eight. Nine ten eleven twelve. "
        b"Then come the last ones. And more words follow.",
    )
    chunks = {c.chunk_ordinal: c for c in search_and_rerank(repository, settings, "one")}
    assert chunks[2].text.endswith("Nine ten eleven twelve.")
    assert chunks[3].text == "Nine ten eleven twelve. Then come the last ones."

    (wide,) = expand_with_neighbors([chunks[3]], repository, settings)

    assert (
        wide.expanded_text
        == "eight.\n\nNine ten eleven twelve. Then come the last ones.\n\nAnd more"
    )


def test_a_picked_passage_keeps_its_date_in_the_prompt() -> None:
    prompts: list[Sequence[Any]] = []

    class Reads(CutOff):
        def stream(self, messages: Any, settings: Any) -> Iterator[str]:
            prompts.append(messages)
            yield "Staff take 28 days [1]."

    clear_dependency_caches()
    app = hermetic_app(
        route_settings(source_dates_in_prompt=True, followups_enabled=False),
        QdrantClient(":memory:"),
    )
    app.dependency_overrides[get_generator] = lambda: Reads("", "")
    with TestClient(app) as client:
        when = datetime(2026, 3, 1)
        upload_and_wait(client, "leave.docx", dated_docx(when, when, "28 days of leave."))
        hit = client.post("/search", json={"query": "leave"}).json()["results"][0]
        client.post(
            "/questions",
            json={"question": "How much leave?", "chunk_ids": [hit["chunk_id"]]},
        )
    clear_dependency_caches()
    assert "date=2026-03" in str(prompts[-1])
