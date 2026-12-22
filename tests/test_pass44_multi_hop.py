"""Pass 44: MULTI_HOP_RETRIEVAL, a second search for what the best passage points to."""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any

import pytest
from qdrant_client import QdrantClient, models

from api.answer_cache import answer_cache_key
from api.embeddings import EmbeddedText
from api.ingest_service import IngestService
from api.llm import ChatMessage, GenerationError
from api.multi_hop import entity_bridge_query, model_bridge_query
from api.pipeline import RagPipeline
from api.repository import VectorRepository
from api.reranking import RerankedChunk
from api.settings import AppSettings
from eval.harness import settings_fingerprint
from tests.factories import in_memory_qdrant, make_test_settings

QUESTION = "Who leads the team that runs Project Kestrel?"
PROJECT = (
    "Project Heron is the support portal. Project Kestrel is the new data warehouse. "
    "It is run by the data platform team. Project Wren is the brand refresh."
)


def _passage(text: str) -> RerankedChunk:
    return RerankedChunk("p1", "projects.md", 1, "Projects", "c1", text, 1.0, 1.0)


def test_the_entity_bridge_names_what_the_matching_sentence_and_the_next_one_add() -> None:
    bridge = entity_bridge_query(QUESTION, [_passage(PROJECT)])
    assert bridge is not None
    words = bridge.split()
    # The sentence about Kestrel, less the question's words, and the one after it, less
    # its names (the "team" there is the link).
    assert {"data", "platform", "warehouse", "team"} <= set(words)
    assert not {"Kestrel", "Project"} & set(words)
    assert "Heron" not in words and "Wren" not in words
    assert entity_bridge_query(QUESTION, []) is None
    # Stored text runs headings into sentences; "running" is "run".
    stored = _passage(
        "## Project Wren Project Wren is the brand refresh. It is run by the design team."
    )
    wren = entity_bridge_query(
        "Which office does the team running Project Wren work from?", [stored]
    )
    assert wren is not None and {"brand", "design"} <= set(wren.split()) and "Wren" not in wren
    assert entity_bridge_query("Who leads Project Kestrel?", [_passage("Project Kestrel.")]) is None


@pytest.mark.parametrize("team", ["HR", "IT"])
def test_the_entity_bridge_keeps_a_two_letter_name(team: str) -> None:
    # Words under three letters (and the stopword "it") were dropped: the bridge said
    # "run team", without the one word that finds the team's document.
    text = f"Project Kestrel is the new warehouse. It is run by the {team} team."
    bridge = entity_bridge_query(QUESTION, [_passage(text)])
    assert bridge is not None and team in bridge.split() and "It" not in bridge.split()


def test_the_entity_bridge_matches_possessives_and_plurals() -> None:
    # "Kestrel's" wasn't the passage's "Kestrel": the name didn't weigh in, and another
    # sentence with the question's plain words won.
    text = (
        "Every team has a lead and a team budget. Project Kestrel is the new warehouse. "
        "It is run by the platform group."
    )
    bridge = entity_bridge_query("Which team lead has Project Kestrel's budget?", [_passage(text)])
    assert bridge is not None
    assert "platform" in bridge and "Kestrel" not in bridge
    services = "The budget is yearly. Each service is approved by the finance office."
    bridge = entity_bridge_query("Who approves services?", [_passage(services)])
    assert bridge is not None and "finance" in bridge and "service" not in bridge


class _Generator:
    def __init__(self, replies: list[str | Exception]) -> None:
        self.replies = replies
        self.calls: list[list[ChatMessage]] = []
        self.max_tokens: list[int] = []

    def complete(self, messages: Sequence[ChatMessage], settings: AppSettings) -> str:
        self.calls.append(list(messages))
        self.max_tokens.append(int(settings.llm_max_tokens))
        reply = self.replies[min(len(self.calls) - 1, len(self.replies) - 1)]
        if isinstance(reply, Exception):
            raise reply
        return reply

    def stream(self, messages: Sequence[ChatMessage], settings: AppSettings) -> Any:
        yield self.complete(messages, settings)


@pytest.mark.parametrize(
    ("reply", "expected"),
    [
        ("Query: data platform team lead", "data platform team lead"),
        ('"data platform team lead"\n', "data platform team lead"),
        ("NONE", None),
        ("none, the passages answer it", None),
        ("**NONE**", None),
        ("**Query:** data platform team lead", "data platform team lead"),
        ("- data platform team lead", "data platform team lead"),
        ("Nonessential travel approver", "Nonessential travel approver"),
        ("", None),
        (QUESTION, None),
        (GenerationError("down"), None),
    ],
)
def test_the_model_bridge_reads_one_query_or_none(
    reply: str | Exception, expected: str | None
) -> None:
    generator = _Generator([reply])
    settings = make_test_settings(multi_hop_max_tokens=32)
    assert model_bridge_query(QUESTION, [_passage(PROJECT)], generator, settings) == expected
    assert generator.max_tokens == [32]
    assert model_bridge_query(QUESTION, [], generator, settings) is None


class _Embedder:
    def embed_texts(self, texts: Sequence[str]) -> list[EmbeddedText]:
        return [
            EmbeddedText(
                dense=[1.0, 0.0, 0.0], sparse=models.SparseVector(indices=[1], values=[1.0])
            )
            for _ in texts
        ]


class _TeamReranker:
    """The team's passage scores only once the query names the team."""

    def score(self, query: str, documents: Sequence[str]) -> list[float]:
        asked = query.casefold()
        return [-10.0 if "Sofia" in d and "platform" not in asked else 1.0 for d in documents]


def _pipeline(generator: _Generator, **settings: Any) -> RagPipeline:
    config = make_test_settings(
        **in_memory_qdrant("multi_hop"),
        chunk_size_tokens=60,
        chunk_overlap_tokens=0,
        rerank_fallback_count=0,
        **settings,
    )
    repository = VectorRepository(QdrantClient(":memory:"))
    ingest = IngestService(repository, _Embedder(), config)
    ingest.ingest(
        "projects.md",
        b"# Projects\nProject Kestrel is the new data warehouse. It is run by the data "
        b"platform team.",
    )
    ingest.ingest(
        "teams.md",
        b"# Teams\nThe data platform team works from Rotterdam. Its lead is Sofia Rinaldi.",
    )
    return RagPipeline(
        repository=repository,
        embedding_provider=_Embedder(),
        reranker=_TeamReranker(),
        generator=generator,
        settings=config,
    )


def _filenames(pipeline: RagPipeline) -> set[str]:
    return {chunk.filename for chunk in pipeline.retrieve(QUESTION).context_chunks}


def test_off_the_linked_document_is_not_searched_for() -> None:
    generator = _Generator(["data platform team"])
    assert _filenames(_pipeline(generator)) == {"projects.md"}
    assert generator.calls == []


def test_the_entity_hop_finds_the_linked_document_without_a_model_call() -> None:
    generator = _Generator(["unused"])
    pipeline = _pipeline(generator, multi_hop_retrieval="entities")
    phase = pipeline.retrieve(QUESTION)
    assert {chunk.filename for chunk in phase.context_chunks} == {"projects.md", "teams.md"}
    # The question's passage first, then the hop's; the trace lists the bridge.
    assert phase.context_chunks[0].filename == "projects.md"
    assert phase.query_variants[0] == QUESTION and "platform" in phase.query_variants[1]
    assert generator.calls == []


def test_the_model_hop_asks_once_and_a_none_keeps_the_first_search() -> None:
    generator = _Generator(["data platform team lead"])
    assert _filenames(_pipeline(generator, multi_hop_retrieval="model")) == {
        "projects.md",
        "teams.md",
    }
    assert len(generator.calls) == 1

    declined = _Generator(["NONE"])
    assert _filenames(_pipeline(declined, multi_hop_retrieval="model")) == {"projects.md"}


def test_a_hop_whose_passages_miss_the_bar_adds_nothing() -> None:
    # The bridge names nothing the team's passage clears the bar for.
    generator = _Generator(["office opening hours"])
    assert _filenames(_pipeline(generator, multi_hop_retrieval="model")) == {"projects.md"}


def test_the_mode_is_in_the_answer_cache_key_and_the_eval_fingerprint() -> None:
    off = make_test_settings()
    on = make_test_settings(multi_hop_retrieval="entities")
    assert answer_cache_key("q", off, None) != answer_cache_key("q", on, None)
    assert "multi_hop_retrieval" not in settings_fingerprint(off, "reranked")
    assert settings_fingerprint(on, "reranked")["multi_hop_retrieval"] == "entities"


def test_a_trace_rerun_makes_no_bridge_call() -> None:
    # POST /traces/{id}/rerun promises no LLM call; with "model" it waited for the model
    # and asked it for a bridge (found by the pass's code review).
    import time

    from api.tracing import QueryTrace

    generator = _Generator(["data platform team lead"])
    pipeline = _pipeline(generator, multi_hop_retrieval="model")
    trace = QueryTrace(
        "t1", time.time(), QUESTION, "sync", "ok", None, [], None, "a", [], None, None
    )
    phase, _ = pipeline.rerun_retrieval(trace, {})
    assert generator.calls == []
    assert {chunk.filename for chunk in phase.context_chunks} == {"projects.md"}


def test_a_decomposed_question_gets_no_bridge_per_part() -> None:
    # Each part went through the hop: in "model", one more model call per part.
    question = "Who runs Project Kestrel and who leads the data platform team?"
    generator = _Generator(
        ["Who runs Project Kestrel?\nWho leads the data platform team?", "unexpected bridge"]
    )
    pipeline = _pipeline(generator, multi_hop_retrieval="model", query_decomposition_enabled=True)
    pipeline.retrieve(question)
    assert len(generator.calls) == 1
