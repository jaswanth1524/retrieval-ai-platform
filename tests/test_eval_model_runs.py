"""Eval runs that need a model, and what their fingerprint says of it."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from eval.compare import Run
from eval.harness import settings_fingerprint
from tests.factories import make_test_settings
from tests.routes_http.support import make_settings as route_settings


def test_a_repeated_question_is_compared_turn_by_turn() -> None:
    run = Run("answer", [{"question": "And then?", "a": 1}, {"question": "And then?", "a": 2}])
    keyed = run.questions()
    assert keyed["And then?"]["a"] == 1
    assert keyed["And then? (#2)"]["a"] == 2


def test_a_follow_up_dataset_records_the_model_that_rewrote_its_questions() -> None:
    settings = make_test_settings()
    assert "llm_model" not in settings_fingerprint(settings, "reranked")
    printed = settings_fingerprint(settings, "reranked", follow_ups=True)
    assert printed["llm_provider"] == settings.llm_provider
    assert printed["condense_max_tokens"] == settings.condense_max_tokens


def test_the_fingerprint_records_query_decomposition() -> None:
    from eval.harness import settings_fingerprint
    from tests.factories import make_test_settings

    fingerprint = settings_fingerprint(
        make_test_settings(query_decomposition_enabled=True), "reranked"
    )
    assert fingerprint["query_decomposition_enabled"] is True
    assert fingerprint["query_decomposition_max_parts"] == 3
    for path in Path("eval/baselines").glob("*.json"):
        recorded = json.loads(path.read_text())["fingerprint"]
        assert recorded["query_decomposition_enabled"] is False, path


def test_the_decomposed_arm_needs_an_llm_and_is_fingerprinted() -> None:
    import pytest

    from eval.harness import ARMS, rank_for_question, settings_fingerprint
    from tests.factories import make_test_settings

    assert "decomposed" in ARMS
    settings = make_test_settings()
    assert settings_fingerprint(settings, "decomposed")["query_decomposition_enabled"] is True
    with pytest.raises(RuntimeError, match="needs an LLM"):
        rank_for_question(
            "a and b?",
            repository=None,
            embedding_provider=None,  # type: ignore[arg-type]
            reranker=None,  # type: ignore[arg-type]
            settings=settings,
            arm="decomposed",
        )


def test_the_dense_and_sparse_arms_are_scoped_like_the_others() -> None:
    from eval.harness import rank_for_question

    seen: list[Any] = []

    class Repository:
        def search_leg(self, settings: Any, embedding: Any, leg: str, query_filter: Any = None):  # type: ignore[no-untyped-def]
            seen.append(query_filter)
            return []

    class Embedder:
        def embed_query(self, text: str) -> Any:
            from tests.test_ingestion import make_embedding

            return make_embedding()

    rank_for_question(
        "q",
        repository=Repository(),
        embedding_provider=Embedder(),  # type: ignore[arg-type]
        reranker=None,  # type: ignore[arg-type]
        settings=route_settings(),
        filenames=["a.md"],
        arm="dense",
    )
    assert seen[0] is not None and "a.md" in str(seen[0])


def test_without_an_llm_the_harness_fails_as_a_provider_does() -> None:
    from api.llm import GenerationError
    from eval.harness import _NoGenerator

    with pytest.raises(GenerationError):
        _NoGenerator().complete([], route_settings())
