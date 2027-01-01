"""Pass 41: the pass 40 leftovers and the RAGAS runner with a local judge."""

from __future__ import annotations

import os
from pathlib import Path
from types import SimpleNamespace

import pytest


def test_ragas_metrics_that_need_a_reference_are_left_out_without_one() -> None:
    # DocRAG's answer sets carry no reference answer, and RAGAS refused the whole default
    # run ("context_precision ... requires the following additional columns").
    from eval.ragas_runner import DEFAULT_METRICS, EvaluationExample, select_metrics

    plain = [EvaluationExample("Q?", "A.", ["ctx"])]
    kept, notes = select_metrics(DEFAULT_METRICS, plain)
    assert kept == ("faithfulness", "answer_relevancy")
    assert len(notes) == 2 and all("no reference" in note for note in notes)
    referenced = [EvaluationExample("Q?", "A.", ["ctx"], reference="A.")]
    assert select_metrics(DEFAULT_METRICS, referenced) == (DEFAULT_METRICS, [])


def test_an_ollama_judge_gets_one_completion_per_call() -> None:
    # LiteLLM refuses n > 1 for Ollama, and answer_relevancy asked for 3 at once.
    from eval.ragas_runner import one_completion_per_call, single_completion_judge

    assert single_completion_judge("ollama_chat/qwen2.5")
    assert single_completion_judge("ollama/llama3.1:8b")
    assert not single_completion_judge("gpt-4o-mini")
    assert not single_completion_judge(None)
    shared = SimpleNamespace(strictness=3)
    single = one_completion_per_call(shared)
    assert single.strictness == 1 and shared.strictness == 3
    plain = SimpleNamespace(name="faithfulness")
    assert one_completion_per_call(plain) is plain


def test_local_judge_embeddings_name_their_model_as_text(monkeypatch: pytest.MonkeyPatch) -> None:
    # RAGAS records ``embeddings.model`` in a usage event that must be a string;
    # FastEmbedEmbeddings' is the loaded model, so every embedding call failed.
    pytest.importorskip("ragas")
    import langchain_community.embeddings as lc_embeddings

    from eval.ragas_runner import load_judges

    class FakeFastEmbed:
        def __init__(self, model_name: str) -> None:
            self.model = object()
            self.model_name = model_name

        def embed_documents(self, texts: list[str]) -> list[list[float]]:
            return [[1.0] for _ in texts]

        def embed_query(self, text: str) -> list[float]:
            return [1.0]

    monkeypatch.setattr(lc_embeddings, "FastEmbedEmbeddings", FakeFastEmbed)
    _, embedder = load_judges(None, "fastembed")
    assert isinstance(embedder.embeddings.model, str)
    assert embedder.embed_query("x") == [1.0]


def test_the_ragas_runner_keeps_usage_reports_off_by_default(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    from eval.ragas_runner import main

    dataset = tmp_path / "answers.jsonl"
    dataset.write_text('{"question": "Q?", "answer": "A.", "contexts": ["ctx"]}\n')
    monkeypatch.delenv("RAGAS_DO_NOT_TRACK", raising=False)
    assert main([str(dataset), "--validate-only"]) == 0
    assert os.environ["RAGAS_DO_NOT_TRACK"] == "true"
    # An explicit choice stands.
    monkeypatch.setenv("RAGAS_DO_NOT_TRACK", "false")
    main([str(dataset), "--validate-only"])
    assert os.environ["RAGAS_DO_NOT_TRACK"] == "false"
