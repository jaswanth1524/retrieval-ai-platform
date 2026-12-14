"""Pass 42: RERANK_PASSAGE_WINDOW (measured, off by default)."""

from __future__ import annotations

from collections.abc import Sequence
from pathlib import Path
from typing import Any

from qdrant_client import QdrantClient, models

from api.answer_cache import answer_cache_key
from api.embeddings import EmbeddedText
from api.ingest_service import IngestService
from api.language_check import language_warning
from api.llm import ChatMessage
from api.parsers.common import DocumentSection
from api.pipeline import RagPipeline
from api.pipeline_core import second_hop_query
from api.repository import VectorRepository
from api.reranking import RerankedChunk, best_window, rerank_candidates_detailed
from api.retrieval import RetrievedChunk
from api.settings import AppSettings
from eval.harness import settings_fingerprint
from tests.factories import in_memory_qdrant, make_test_settings

FILLER = " ".join(f"Sentence {n} talks about office chairs and desks." for n in range(30))
PASSAGE = FILLER + " The parking permit costs forty dollars a month."


def test_best_window_reads_the_part_of_a_long_passage_the_question_is_about() -> None:
    window = best_window("How much is a parking permit?", "a.md", "Perks", PASSAGE, 200)
    assert len(window) <= 200
    assert window.startswith("a.md › Perks\n")
    assert "parking permit costs forty dollars" in window


def test_best_window_reads_the_start_when_nothing_matches_or_all_fits() -> None:
    head = ("a.md › Perks\n" + PASSAGE)[:200]
    assert best_window("What about holidays?", "a.md", "Perks", PASSAGE, 200) == head
    assert best_window("parking", "a.md", "Perks", "Short.", 200) == "a.md › Perks\nShort."


class _Reranker:
    def __init__(self) -> None:
        self.documents: list[str] = []

    def score(self, query: str, documents: Sequence[str]) -> list[float]:
        self.documents = list(documents)
        return [0.0] * len(documents)


def _candidate() -> RetrievedChunk:
    values: dict[str, Any] = {
        "point_id": "p",
        "filename": "a.md",
        "page": 1,
        "section": "Perks",
        "chunk_id": "c",
        "text": PASSAGE,
        "score": 1.0,
    }
    return RetrievedChunk(**values)


def test_the_reranker_reads_the_head_by_default_and_the_best_window_when_asked() -> None:
    reranker = _Reranker()
    question = "How much is a parking permit?"
    rerank_candidates_detailed(question, [_candidate()], reranker, make_test_settings())
    assert "parking" not in reranker.documents[0]
    best = make_test_settings(rerank_passage_window="best")
    rerank_candidates_detailed(question, [_candidate()], reranker, best)
    assert "parking permit" in reranker.documents[0] and len(reranker.documents[0]) <= 800


def test_the_window_is_in_the_answer_cache_key_and_named_in_eval_runs_only_when_on() -> None:
    plain, best = make_test_settings(), make_test_settings(rerank_passage_window="best")
    assert answer_cache_key("q", plain, None) != answer_cache_key("q", best, None)
    assert "rerank_passage_window" not in settings_fingerprint(plain, "retrieval")
    assert settings_fingerprint(best, "retrieval")["rerank_passage_window"] == "best"


# INSUFFICIENT_CONTEXT_SECOND_HOP (measured, off by default) ---------------------------


def test_second_hop_query_adds_the_names_and_figures_the_passages_hold() -> None:
    passage = RerankedChunk(
        point_id="p",
        filename="a.md",
        page=1,
        section="Budget",
        chunk_id="c",
        text="The budget form B-12 is approved by Alice Smith. Approval takes 3 days.",
        retrieval_score=1.0,
        rerank_score=0.9,
    )
    query = "Who manages the person who approves the budget form?"
    assert second_hop_query(query, [passage]) == f"{query} B-12 Alice Smith 3"
    plain = RerankedChunk(**{**passage.__dict__, "text": "nothing named here at all."})
    assert second_hop_query(query, [plain]) is None


class _NameReranker:
    """Scores the reporting line high only once the query names who it is about."""

    def score(self, query: str, documents: Sequence[str]) -> list[float]:
        asked = set(query.casefold().split())
        return [-10.0 if "reports" in d and "alice" not in asked else 1.0 for d in documents]


class _Embedder:
    def embed_texts(self, texts: Sequence[str]) -> list[EmbeddedText]:
        return [
            EmbeddedText(
                dense=[1.0, 0.0, 0.0], sparse=models.SparseVector(indices=[1], values=[1.0])
            )
            for _ in texts
        ]


class _Generator:
    def __init__(self, answers: list[str]) -> None:
        self.answers = answers
        self.calls = 0

    def complete(self, messages: Sequence[ChatMessage], settings: AppSettings) -> str:
        self.calls += 1
        return self.answers[min(self.calls - 1, len(self.answers) - 1)]

    def stream(self, messages: Sequence[ChatMessage], settings: AppSettings) -> Any:
        yield self.complete(messages, settings)


def _pipeline(generator: _Generator, **settings: Any) -> RagPipeline:
    config = make_test_settings(
        **in_memory_qdrant("second_hop"),
        chunk_size_tokens=40,
        chunk_overlap_tokens=0,
        rerank_fallback_count=0,
        **settings,
    )
    repository = VectorRepository(QdrantClient(":memory:"))
    ingest = IngestService(repository, _Embedder(), config)
    ingest.ingest("budget.md", b"# Budget\nThe budget form is approved by Alice Smith.")
    ingest.ingest("people.md", b"# People\nAlice Smith reports to Bob Jones.")
    return RagPipeline(
        repository=repository,
        embedding_provider=_Embedder(),
        reranker=_NameReranker(),
        generator=generator,
        settings=config,
    )


DECLINE = "The provided documents do not contain enough information to answer this."


def test_an_uncovered_answer_is_tried_once_more_only_when_the_setting_is_on() -> None:
    question = "Who manages the person who approves the budget form?"
    off = _Generator([DECLINE, "Bob Jones [2]."])
    assert _pipeline(off).answer(question).answer == DECLINE
    assert off.calls == 1

    on = _Generator([DECLINE, "Alice Smith [1] reports to Bob Jones [2]."])
    grounded = _pipeline(on, insufficient_context_second_hop=True).answer(question)
    assert on.calls == 2
    assert grounded.answer_status == "answered"
    assert {source.filename for source in grounded.sources} == {"budget.md", "people.md"}


def test_a_second_hop_that_still_declines_keeps_the_first_answer() -> None:
    question = "Who manages the person who approves the budget form?"
    still = _Generator([DECLINE, "The documents still do not contain enough information."])
    grounded = _pipeline(still, insufficient_context_second_hop=True).answer(question)
    assert still.calls == 2 and grounded.answer == DECLINE
    assert [source.filename for source in grounded.sources] == []


# The ingest warning for a non-English document under an English-only dense model ------


def _sections(path: str) -> list[DocumentSection]:
    text = Path(path).read_text(encoding="utf-8")
    return [DocumentSection(filename=Path(path).name, page=1, section="", text=text)]


def test_a_non_english_document_is_flagged_only_under_an_english_only_model() -> None:
    spanish = _sections("eval/corpus_multilingual/politica_de_viajes.md")
    german = _sections("eval/corpus_multilingual/urlaubsrichtlinie.md")
    english = _sections("eval/corpus_handbook/travel_policy.md")
    model = "BAAI/bge-small-en-v1.5"
    assert language_warning(spanish, model) is not None
    assert language_warning(german, model) is not None
    assert language_warning(english, model) is None
    assert language_warning(spanish, "intfloat/multilingual-e5-large") is None
    short = [DocumentSection(filename="a.md", page=1, section="", text="Hola, ¿qué tal?")]
    assert language_warning(short, model) is None


def test_the_warning_reaches_the_ingest_result() -> None:
    settings = make_test_settings(**in_memory_qdrant("language"))
    repository = VectorRepository(QdrantClient(":memory:"))
    content = Path("eval/corpus_multilingual/securite_informatique.md").read_bytes()
    outcome = IngestService(repository, _Embedder(), settings).ingest("securite.md", content)
    assert any("isn't English" in warning for warning in outcome.warnings)
    english = Path("eval/corpus_handbook/security_policy.md").read_bytes()
    plain = IngestService(repository, _Embedder(), settings).ingest("security.md", english)
    assert plain.warnings == ()


def test_an_english_spreadsheet_is_not_flagged_as_another_language() -> None:
    rows = " ".join(
        f"Widget{n} Blue Large Warehouse North Shelf {n} Acme Supplies Stock" for n in range(20)
    )
    sheet = [DocumentSection(filename="inventory.xlsx", page=1, section="", text=rows)]
    assert language_warning(sheet, "BAAI/bge-small-en-v1.5") is None
    cjk = [DocumentSection(filename="j.md", page=1, section="", text="旅行規程 " * 60)]
    assert language_warning(cjk, "BAAI/bge-small-en-v1.5") is not None
