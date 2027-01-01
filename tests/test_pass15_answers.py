"""Pass 15 answer and tuning fixes: the re-check's rules, the score report's sample and
filters, trace diffs, degraded answers kept out of the cache, summary parts that fail,
query-log documents, follow-up language, and candidates' source numbers."""

from __future__ import annotations

from dataclasses import replace

from api.query_log import logged_query
from tests.helpers.traces import query_trace, trace_candidate, trace_config

# --- re-check -----------------------------------------------------------------------


# --- score report -------------------------------------------------------------------


# --- trace diff ---------------------------------------------------------------------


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


# --- follow-ups ---------------------------------------------------------------------


# --- CLI ----------------------------------------------------------------------------


# --- summaries of part of a document ------------------------------------------------
