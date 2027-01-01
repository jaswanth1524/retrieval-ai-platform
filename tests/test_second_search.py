"""A question the first search left uncovered is searched once more."""

from __future__ import annotations

from typing import Any

from api.generation import GenerationError
from api.pipeline_core import second_hop_query
from api.reranking import RerankedChunk
from tests.helpers.second_search import DECLINE, ScriptedGenerator, two_document_pipeline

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


def test_an_uncovered_answer_is_tried_once_more_only_when_the_setting_is_on() -> None:
    question = "Who manages the person who approves the budget form?"
    off = ScriptedGenerator([DECLINE, "Bob Jones [2]."])
    assert two_document_pipeline(off).answer(question).answer == DECLINE
    assert off.calls == 1

    on = ScriptedGenerator([DECLINE, "Alice Smith [1] reports to Bob Jones [2]."])
    grounded = two_document_pipeline(on, insufficient_context_second_hop=True).answer(question)
    assert on.calls == 2
    assert grounded.answer_status == "answered"
    assert {source.filename for source in grounded.sources} == {"budget.md", "people.md"}


def test_a_second_hop_that_still_declines_keeps_the_first_answer() -> None:
    question = "Who manages the person who approves the budget form?"
    still = ScriptedGenerator([DECLINE, "The documents still do not contain enough information."])
    grounded = two_document_pipeline(still, insufficient_context_second_hop=True).answer(question)
    assert still.calls == 2 and grounded.answer == DECLINE
    assert [source.filename for source in grounded.sources] == []


def test_a_second_hop_that_fails_keeps_the_first_answer() -> None:
    class Fails(ScriptedGenerator):
        def complete(self, messages: Any, settings: Any) -> str:
            if self.calls:
                raise GenerationError("the model went away")
            return super().complete(messages, settings)

    pipeline = two_document_pipeline(Fails([DECLINE]), insufficient_context_second_hop=True)
    grounded = pipeline.answer("Who manages the person who approves the budget form?")
    assert grounded.answer == DECLINE and grounded.sources == []
