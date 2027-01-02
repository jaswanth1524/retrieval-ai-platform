"""Steps an answer can do without (a second search, a spreadsheet's figure): when one
fails, whatever failed, the reader gets the normal answer, and it isn't cached."""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path
from typing import Any

import httpx
import pytest
from qdrant_client.http.exceptions import ResponseHandlingException

from api.embeddings import EmbeddingError
from api.generation import GenerationError
from api.llm import was_degraded
from api.parsers.common import DocumentError
from api.pipeline import QuestionAbandoned, RagPipeline
from api.repository import VectorRepository
from api.reranking import RerankingError
from api.run_coordination import drain, wait_for_model
from api.tracing import TraceStore
from tests.helpers.calculations import SALES, PlanningGenerator, ask_about_sales, asking
from tests.helpers.second_search import DECLINE, ScriptedGenerator, two_document_pipeline
from tests.routes_http.support import upload_and_wait

QUESTION = "Who manages the person who approves the budget form?"
FAILURES = [
    GenerationError("model"),
    RerankingError("reranker"),
    EmbeddingError("embedding"),
    ResponseHandlingException(httpx.ConnectError("store")),
    ConnectionError("store"),
    TimeoutError("store"),
    RuntimeError("anything"),
]


def _failing_after(first: Callable[..., Any], calls: int, failure: Exception) -> Callable[..., Any]:
    left = [calls]

    def call(*args: Any, **kwargs: Any) -> Any:
        left[0] -= 1
        if left[0] < 0:
            raise failure
        return first(*args, **kwargs)

    return call


def _second_hop(generator: ScriptedGenerator) -> RagPipeline:
    return two_document_pipeline(
        generator, insufficient_context_second_hop=True, ollama_max_parallel=1
    )


@pytest.mark.parametrize("failure", FAILURES, ids=lambda failure: type(failure).__name__)
def test_a_second_search_that_fails_keeps_the_first_answer(
    failure: Exception, monkeypatch: pytest.MonkeyPatch
) -> None:
    generator = ScriptedGenerator([DECLINE, "Alice Smith [1] reports to Bob Jones [2]."])
    pipeline = _second_hop(generator)
    traces = TraceStore(10)
    pipeline._trace_store = traces
    monkeypatch.setattr(
        pipeline,
        "_retrieve_for_answer",
        _failing_after(pipeline._retrieve_for_answer, 1, failure),
    )
    grounded = pipeline.answer(QUESTION)
    assert grounded.answer == DECLINE and grounded.answer_status == "insufficient_context"
    assert generator.calls == 1 and was_degraded()
    trace = traces.get(str(grounded.trace_id))
    assert trace is not None
    assert (trace.answer, trace.error) == (DECLINE, None)  # the answer's, not an error's
    # The place at the local model is free again.
    drain(wait_for_model(pipeline._settings, lambda: True)).release()


def test_a_reader_who_leaves_during_the_second_search_stops_it(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    pipeline = _second_hop(ScriptedGenerator([DECLINE]))
    monkeypatch.setattr(
        pipeline,
        "_retrieve_for_answer",
        _failing_after(pipeline._retrieve_for_answer, 1, QuestionAbandoned()),
    )
    with pytest.raises(QuestionAbandoned):
        pipeline.answer(QUESTION)
    drain(wait_for_model(pipeline._settings, lambda: True)).release()


@pytest.mark.parametrize("failure", FAILURES, ids=lambda failure: type(failure).__name__)
def test_a_calculation_that_fails_leaves_the_normal_answer(
    failure: Exception, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    generator = PlanningGenerator()
    with asking(tmp_path, generator, answer_cache_ttl_seconds=600) as client:
        assert upload_and_wait(client, "sales.csv", SALES)["state"] == "done"
        with monkeypatch.context() as patch:

            def lost(*args: Any, **kwargs: Any) -> str:
                raise failure

            patch.setattr(VectorRepository, "content_sha256_of", lost)
            answered = ask_about_sales(client)
        assert answered["answer"] == generator.answer
        assert answered["sources"][0]["calculation"] is None
        # Not from the cache: the store is back, so the figure is worked out.
        again = ask_about_sales(client)
        assert again["cached"] is False and again["sources"][0]["calculation"] is not None


def test_a_sheet_that_cannot_be_read_is_no_passing_failure(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def unreadable(*args: Any, **kwargs: Any) -> Any:
        raise DocumentError("not a table")

    with asking(tmp_path, PlanningGenerator(), answer_cache_ttl_seconds=600) as client:
        assert upload_and_wait(client, "sales.csv", SALES)["state"] == "done"
        monkeypatch.setattr("api.pipeline_core.over_tables", unreadable)
        assert ask_about_sales(client)["cached"] is False
        assert ask_about_sales(client)["cached"] is True
