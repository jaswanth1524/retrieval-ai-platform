"""Pass 15 answer and tuning fixes: the re-check's rules, the score report's sample and
filters, trace diffs, degraded answers kept out of the cache, summary parts that fail,
query-log documents, follow-up language, and candidates' source numbers."""

from __future__ import annotations

import random
import time
from dataclasses import replace
from typing import Any

from api.query_log import LoggedQuery, logged_query
from api.relevance import _best_bar, score_report, trace_diff
from api.reranking import RerankedChunk
from api.retrieval import RetrievedChunk
from api.routes.traces import _recheck_rows
from api.tracing import (
    TraceSummary,
    build_trace_candidates,
)
from tests.helpers.answers import scored_file
from tests.helpers.traces import query_trace, trace_candidate, trace_config

# --- re-check -----------------------------------------------------------------------


def _row(question: str, **fields: Any) -> LoggedQuery:
    values: dict[str, Any] = {
        "created_at": time.time(),
        "workspace": "",
        "question": question,
        "status": "insufficient_context",
        "top_score": None,
        "mode": "stream",
        "trace_id": None,
    }
    values.update(fields)
    return LoggedQuery(**values)


class _Phase:
    def __init__(self, top: RerankedChunk | None, below: bool = False) -> None:
        self.scored_chunks = [top] if top is not None else []
        self.context_chunks = [top] if top is not None else []
        self.below_min_score = below


class _Pipeline:
    def __init__(self, results: dict[str, Any]) -> None:
        self.results = results
        self.searched: list[str] = []

    def retrieve(self, query: str, **kwargs: object) -> Any:
        self.searched.append(query)
        result = self.results[query]
        if isinstance(result, Exception):
            raise result
        return result


def test_a_refusal_over_the_same_passage_is_not_covered_now() -> None:
    pipeline = _Pipeline(
        {
            "same?": _Phase(scored_file("a.md", 0.81)),
            "better?": _Phase(scored_file("a.md", 0.9)),
            "elsewhere?": _Phase(scored_file("new.md", 0.5)),
            "never?": _Phase(scored_file("a.md", 0.3)),
            "still weak?": _Phase(scored_file("a.md", 0.05), below=True),
        }
    )
    rows = [
        _row("same?", top_score=0.8, top_filename="a.md"),
        _row("better?", top_score=0.8, top_filename="a.md"),
        _row("elsewhere?", top_score=0.8, top_filename="a.md"),
        _row("never?"),
        _row("still weak?", top_score=0.01),
    ]

    items, stopped = _recheck_rows(rows, pipeline, 0)  # type: ignore[arg-type]

    assert not stopped
    assert {item.question: item.covered_now for item in items} == {
        "same?": False,
        "better?": True,
        "elsewhere?": True,
        "never?": True,
        "still weak?": False,
    }


def test_the_recheck_searches_the_rewrite_skips_summaries_and_isolates_errors() -> None:
    pipeline = _Pipeline(
        {
            "What about part-timers' leave?": _Phase(scored_file("leave.md", 0.7)),
            "broken?": RuntimeError("qdrant down"),
        }
    )
    rows = [
        _row('Summarize the document "a.pdf".', kind="summary"),
        _row("what about part-timers?", retrieval_query="What about part-timers' leave?"),
        _row("broken?"),
    ]

    items, _ = _recheck_rows(rows, pipeline, 0)  # type: ignore[arg-type]

    assert pipeline.searched == ["What about part-timers' leave?", "broken?"]
    assert items[0].question == "what about part-timers?" and items[0].covered_now
    assert items[1].error is not None and not items[1].covered_now


def test_the_recheck_stops_when_its_time_is_up() -> None:
    class Slow(_Pipeline):
        def retrieve(self, query: str, **kwargs: object) -> Any:
            time.sleep(0.05)
            return super().retrieve(query)

    pipeline = Slow({f"q{n}?": _Phase(None) for n in range(20)})
    items, stopped = _recheck_rows(
        [_row(f"q{n}?") for n in range(20)],
        pipeline,  # type: ignore[arg-type]
        0.12,
    )

    assert stopped and 1 <= len(items) < 20


# --- score report -------------------------------------------------------------------


def _summary(score: float, status: str, **fields: Any) -> TraceSummary:
    values: dict[str, Any] = {
        "trace_id": str(random.random()),
        "created_at": 0.0,
        "question": "q",
        "mode": "stream",
        "status": "ok",
        "llm_provider": "ollama",
        "total_ms": 1.0,
        "candidate_count": 1,
        "kept_count": 1,
        "answer_status": status,
        "top_rerank_score": score,
    }
    values.update(fields)
    return TraceSummary(**values)


def test_the_best_bar_matches_a_count_over_every_trace() -> None:
    rng = random.Random(7)
    for _ in range(50):
        answered = [round(rng.random(), 2) for _ in range(rng.randint(0, 30))]
        unanswered = [round(rng.random() * 0.6, 2) for _ in range(rng.randint(0, 30))]
        bar, wrong = _best_bar(answered, unanswered)
        assert wrong == sum(s < bar for s in answered) + sum(s >= bar for s in unanswered)
        scores = sorted({*answered, *unanswered})
        bars = [0.0, *((a + b) / 2 for a, b in zip(scores, scores[1:], strict=False)), 1.0]
        assert wrong == min(
            sum(s < b for s in answered) + sum(s >= b for s in unanswered) for b in bars
        )


def test_the_report_leaves_out_other_rerankers_picked_passages_and_summaries() -> None:
    summaries = [
        _summary(0.9, "answered", reranker_model="jina"),
        _summary(0.9, "answered", reranker_model="minilm"),
        _summary(0.01, "answered", reranker_model="jina", gated=False),
        _summary(0.5, "answered", kind="summary"),
        _summary(0.02, "insufficient_context", reranker_model=None),
    ]

    report = score_report(summaries, 0.15, reranker_model="jina")

    assert report.answered_count == 1 and report.unanswered_count == 1
    assert report.left_out == 3


# --- trace diff ---------------------------------------------------------------------


def test_a_score_that_moved_is_a_change_and_an_unrecorded_setting_is_not() -> None:
    a = query_trace([trace_candidate("p1", 0.9), trace_candidate("p2", 0.5)], trace_config())
    b = query_trace(
        [trace_candidate("p1", 0.6), trace_candidate("p2", 0.505)],
        trace_config(rerank_candidates=50, reranker_onnx_file="model_int8.onnx"),
    )

    diff = trace_diff(a, b)

    assert [c.point_id for c in diff.candidates] == ["p1"]
    assert diff.settings == []
    c = query_trace([trace_candidate("p1", 0.9)], trace_config(rerank_candidates=20))
    assert [s.name for s in trace_diff(b, c).settings] == ["rerank_candidates"]


# --- degraded answers ---------------------------------------------------------------


# --- summary parts ------------------------------------------------------------------


# --- query log ----------------------------------------------------------------------


def test_the_log_counts_the_documents_an_answer_cited() -> None:
    cited = replace(trace_candidate("p1", 0.9), filename="cited.md", source_number=1, cited=True)
    uncited = replace(trace_candidate("p2", 0.8), filename="other.md", source_number=2)
    trace = replace(
        query_trace([cited, uncited], trace_config()),
        condensed_question="What about part-timers' leave?",
        question="what about part-timers?",
    )

    row = logged_query(trace)

    assert row.filenames == ("cited.md",)
    assert row.kind == "question" and row.top_filename == "cited.md"
    assert row.retrieval_query == "What about part-timers' leave?"
    # Nothing cited (or traced before citations were recorded): the prompt's documents.
    assert logged_query(query_trace([trace_candidate("p1", 0.9)], trace_config())).filenames == (
        "a.md",
    )


def test_a_summary_is_logged_as_one() -> None:
    trace = replace(query_trace([], trace_config(filenames=["a.pdf"])), kind="summary")
    row = logged_query(trace)
    assert row.kind == "summary" and row.filenames == ("a.pdf",)


# --- source numbers -----------------------------------------------------------------


def _retrieved(point_id: str) -> RetrievedChunk:
    return RetrievedChunk(
        point_id=point_id,
        filename="a.md",
        page=1,
        section="",
        chunk_id=point_id,
        text="t",
        score=0.5,
    )


def test_candidates_carry_their_prompt_number_and_whether_they_were_cited() -> None:
    chunks = [scored_file(name, score) for name, score in (("p1", 0.9), ("p2", 0.8), ("p3", 0.7))]
    candidates = build_trace_candidates(
        [_retrieved("p1"), _retrieved("p2"), _retrieved("p3")],
        chunks,
        chunks,
        chunks,
        min_score=0.1,
        context_budget_dropped_ids={"p2"},
        cited_source_numbers={2},
    )

    numbers = {c.point_id: (c.source_number, c.cited) for c in candidates}
    assert numbers == {"p1": (1, False), "p2": (None, False), "p3": (2, True)}


# --- follow-ups ---------------------------------------------------------------------


# --- CLI ----------------------------------------------------------------------------


# --- summaries of part of a document ------------------------------------------------
