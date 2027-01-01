"""Pass 47: answers, streaming, Continue and ``/v1`` (each fails on the code before)."""

from __future__ import annotations

from typing import Any

from api.generation import GenerationError
from tests.helpers.second_search import DECLINE, ScriptedGenerator, two_document_pipeline

# ---- C1: /v1 streaming -----------------------------------------------------------------------


# ---- C2, C3, C6: Continue --------------------------------------------------------------------


# ---- C4: a second hop that fails --------------------------------------------------------------


def test_a_second_hop_that_fails_keeps_the_first_answer() -> None:
    class Fails(ScriptedGenerator):
        def complete(self, messages: Any, settings: Any) -> str:
            if self.calls:
                raise GenerationError("the model went away")
            return super().complete(messages, settings)

    pipeline = two_document_pipeline(Fails([DECLINE]), insufficient_context_second_hop=True)
    grounded = pipeline.answer("Who manages the person who approves the budget form?")
    assert grounded.answer == DECLINE and grounded.sources == []


# ---- C5: clipped neighbours -------------------------------------------------------------------


# ---- C6: the small ones -----------------------------------------------------------------------
