"""RERANK_PASSAGE_WINDOW (measured, off by default)."""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any

from api.answer_cache import answer_cache_key
from api.reranking import best_window, rerank_candidates_detailed
from api.retrieval import RetrievedChunk
from eval.harness import settings_fingerprint
from tests.factories import make_test_settings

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
