from __future__ import annotations

import importlib
import json
import os
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from eval.ragas_runner import (
    EvaluationDataError,
    EvaluationExample,
    RagasUnavailableError,
    load_examples,
    load_ragas_runtime,
    main,
    parse_metric_names,
    result_to_jsonable,
    run_ragas_evaluation,
)

SAMPLE_DATASET_PATH = (
    Path(__file__).resolve().parent.parent / "eval" / "datasets" / "sample_eval.jsonl"
)


def test_evaluation_example_accepts_docrag_and_ragas_field_names() -> None:
    example = EvaluationExample.from_mapping(
        {
            "question": "What is DocRAG?",
            "answer": "A document Q&A app.",
            "contexts": ["DocRAG answers from uploaded docs."],
            "ground_truth": "DocRAG is a document Q&A app.",
        }
    )

    assert example.to_ragas_row() == {
        "user_input": "What is DocRAG?",
        "response": "A document Q&A app.",
        "retrieved_contexts": ["DocRAG answers from uploaded docs."],
        "reference": "DocRAG is a document Q&A app.",
    }

    ragas_named = EvaluationExample.from_mapping(
        {
            "user_input": "Question?",
            "response": "Answer.",
            "retrieved_contexts": ["Context."],
        }
    )
    assert ragas_named.reference is None


def test_load_examples_supports_jsonl(tmp_path: Path) -> None:
    path = tmp_path / "examples.jsonl"
    path.write_text(
        json.dumps(
            {
                "question": "Q1",
                "answer": "A1",
                "contexts": ["C1"],
                "reference": "R1",
            }
        )
        + "\n\n",
        encoding="utf-8",
    )

    examples = load_examples(path)

    assert len(examples) == 1
    assert examples[0].question == "Q1"


def test_load_examples_supports_json_object_with_examples(tmp_path: Path) -> None:
    path = tmp_path / "examples.json"
    path.write_text(
        json.dumps({"examples": [{"question": "Q", "answer": "A", "contexts": ["C"]}]}),
        encoding="utf-8",
    )

    assert load_examples(path)[0].answer == "A"


def test_load_examples_rejects_malformed_rows(tmp_path: Path) -> None:
    path = tmp_path / "bad.json"
    path.write_text(
        json.dumps([{"question": "Q", "answer": "A", "contexts": []}]),
        encoding="utf-8",
    )

    with pytest.raises(EvaluationDataError, match="contexts"):
        load_examples(path)


def test_run_ragas_evaluation_uses_ragas_row_shape_with_fakes() -> None:
    seen: dict[str, Any] = {}

    def dataset_factory(rows: list[dict[str, Any]]) -> dict[str, Any]:
        seen["rows"] = rows
        return {"dataset_rows": rows}

    def evaluate_func(**kwargs: Any) -> dict[str, Any]:
        seen["kwargs"] = kwargs
        return {"faithfulness": 1.0}

    result = run_ragas_evaluation(
        [
            EvaluationExample(
                question="Q",
                answer="A",
                contexts=["C"],
                reference="R",
            )
        ],
        evaluate_func=evaluate_func,
        dataset_factory=dataset_factory,
        metric_objects=["faithfulness"],
    )

    assert result == {"faithfulness": 1.0}
    assert seen["rows"] == [
        {
            "user_input": "Q",
            "response": "A",
            "retrieved_contexts": ["C"],
            "reference": "R",
        }
    ]
    assert seen["kwargs"]["dataset"] == {"dataset_rows": seen["rows"]}
    assert seen["kwargs"]["metrics"] == ["faithfulness"]
    assert seen["kwargs"]["raise_exceptions"] is False
    assert seen["kwargs"]["show_progress"] is False


def test_load_ragas_runtime_reports_optional_import_failure(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    real_import_module = importlib.import_module

    def fake_import_module(name: str, package: str | None = None) -> Any:
        if name == "ragas":
            raise ModuleNotFoundError("ragas unavailable")
        return real_import_module(name, package)

    monkeypatch.setattr(importlib, "import_module", fake_import_module)

    with pytest.raises(RagasUnavailableError, match="RAGAS evaluation dependencies"):
        load_ragas_runtime(("faithfulness",))


def test_parse_metric_names_requires_at_least_one_metric() -> None:
    assert parse_metric_names("faithfulness, answer_relevancy") == (
        "faithfulness",
        "answer_relevancy",
    )
    with pytest.raises(EvaluationDataError):
        parse_metric_names(" , ")


def test_result_to_jsonable_prefers_to_dict() -> None:
    class Result:
        def to_dict(self) -> dict[str, float]:
            return {"score": 0.5}

    assert result_to_jsonable(Result()) == {"score": 0.5}


def test_shipped_sample_dataset_loads_via_load_examples() -> None:
    examples = load_examples(SAMPLE_DATASET_PATH)

    assert len(examples) >= 5
    assert all(example.contexts for example in examples)


def test_main_validate_only_on_shipped_dataset_returns_zero(
    capsys: pytest.CaptureFixture[str],
) -> None:
    exit_code = main([str(SAMPLE_DATASET_PATH), "--validate-only"])

    assert exit_code == 0
    assert "validated" in capsys.readouterr().out


def test_main_validate_only_on_malformed_dataset_returns_two(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    bad_dataset = tmp_path / "bad.jsonl"
    bad_dataset.write_text("not json\n", encoding="utf-8")

    exit_code = main([str(bad_dataset), "--validate-only"])

    assert exit_code == 2
    assert "error:" in capsys.readouterr().err


def test_main_validate_only_never_imports_ragas(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def fail_if_called(name: str, *args: Any, **kwargs: Any) -> Any:
        if name in {"ragas", "ragas.metrics", "datasets"}:
            raise AssertionError(f"--validate-only must not import {name}")
        return real_import_module(name, *args, **kwargs)

    real_import_module = importlib.import_module
    monkeypatch.setattr(importlib, "import_module", fail_if_called)

    assert main([str(SAMPLE_DATASET_PATH), "--validate-only"]) == 0


def test_a_run_where_every_judge_call_failed_is_reported_not_passed() -> None:
    from eval.ragas_runner import all_scores_missing

    nan = float("nan")
    assert all_scores_missing({"rows": [{"faithfulness": nan, "answer_relevancy": nan}]})
    assert all_scores_missing({})
    assert not all_scores_missing({"rows": [{"faithfulness": 0.9, "answer_relevancy": nan}]})
    assert not all_scores_missing({"faithfulness": 0.8})


def test_a_metric_that_scored_nothing_is_named_and_nan_is_written_as_null() -> None:
    from eval.ragas_runner import metrics_without_scores, nan_to_none

    nan = float("nan")
    payload = {
        "rows": [
            {"faithfulness": 0.9, "answer_relevancy": nan, "index": 0},
            {"faithfulness": nan, "answer_relevancy": nan, "index": 1},
        ]
    }
    assert metrics_without_scores(payload) == ["answer_relevancy"]
    assert metrics_without_scores({"faithfulness": nan, "context_recall": 1.0}) == ["faithfulness"]
    assert metrics_without_scores({"rows": [{"faithfulness": 0.5}]}) == []
    assert nan_to_none(payload)["rows"][0] == {
        "faithfulness": 0.9,
        "answer_relevancy": None,
        "index": 0,
    }


def test_a_run_with_one_unscored_metric_fails(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    import eval.ragas_runner as runner

    monkeypatch.setattr(runner, "load_judges", lambda llm, embeddings: (None, None))
    monkeypatch.setattr(
        runner,
        "run_ragas_evaluation",
        lambda *args, **kwargs: {"faithfulness": 0.9, "answer_relevancy": float("nan")},
    )

    assert runner.main([str(SAMPLE_DATASET_PATH)]) == 1
    assert "answer_relevancy" in capsys.readouterr().err


def test_judges_are_passed_through_to_ragas_only_when_given() -> None:
    from eval.ragas_runner import EvaluationExample, run_ragas_evaluation

    seen: list[dict[str, object]] = []

    def evaluate(**kwargs: object) -> dict[str, float]:
        seen.append(kwargs)
        return {"faithfulness": 1.0}

    example = EvaluationExample.from_mapping(
        {"question": "q", "answer": "a", "contexts": ["c"], "reference": "r"}
    )
    common = {"evaluate_func": evaluate, "dataset_factory": list, "metric_objects": ["m"]}
    run_ragas_evaluation([example], **common)  # type: ignore[arg-type]
    run_ragas_evaluation([example], llm="judge", embeddings="emb", **common)  # type: ignore[arg-type]

    assert "llm" not in seen[0] and "embeddings" not in seen[0]
    assert seen[1]["llm"] == "judge" and seen[1]["embeddings"] == "emb"


@pytest.mark.filterwarnings("ignore::DeprecationWarning")
def test_the_locked_ragas_exposes_every_default_metric() -> None:
    # CI only imports the eval extra; this catches a RAGAS release that drops a metric
    # the documented command asks for.
    pytest.importorskip("ragas")
    from eval.ragas_runner import DEFAULT_METRICS, load_ragas_runtime

    _, _, metrics = load_ragas_runtime(DEFAULT_METRICS)
    assert len(metrics) == len(DEFAULT_METRICS)


def test_ragas_contexts_are_the_prompts_passages_with_their_neighbour_text() -> None:
    from eval.answer_eval import _contexts_from_prompt

    content = (
        "Question:\nHow long?\n\nContext:\n"
        "[1] filename=a.md; page=1; section=Leave\nBefore. Leave is 28 days. After.\n\n"
        "[2] filename=b.md; page=2; section=Pay\nPaid monthly.\n\n"
        "Instructions:\n- Use only the context above."
    )
    messages = [{"role": "system", "content": "s"}, {"role": "user", "content": content}]
    assert _contexts_from_prompt(messages) == [
        "Before. Leave is 28 days. After.",
        "Paid monthly.",
    ]
    assert _contexts_from_prompt([{"role": "user", "content": "no context here"}]) == []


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


def test_a_first_row_without_a_reference_keeps_the_others(tmp_path: Path) -> None:
    # datasets takes its columns from the first row, and RAGAS checks the first sample's.
    seen: list[dict[str, Any]] = []

    def factory(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
        columns = list(rows[0])
        seen.extend({name: row.get(name) for name in columns} for row in rows)
        return seen

    examples = [
        EvaluationExample("q1", "a", ["c"]),
        EvaluationExample("q2", "a", ["c"], "R2"),
        EvaluationExample("q3", "a", ["c"]),
        EvaluationExample("q4", "a", ["c"], "R4"),
    ]
    run_ragas_evaluation(
        examples, evaluate_func=lambda **_: {}, dataset_factory=factory, metric_objects=["m"]
    )
    assert seen[0]["reference"] is not None
    assert {row["user_input"]: row["reference"] for row in seen} == {
        "q1": None,
        "q2": "R2",
        "q3": None,
        "q4": "R4",
    }


def test_ragas_accepts_a_mixed_reference_column() -> None:
    datasets = pytest.importorskip("datasets")
    schema = pytest.importorskip("ragas.dataset_schema")

    seen: dict[str, Any] = {}

    def evaluate(**kwargs: Any) -> dict[str, Any]:
        seen.update(kwargs)
        return {}

    run_ragas_evaluation(
        [EvaluationExample("q1", "a", ["c"]), EvaluationExample("q2", "a", ["c"], "R2")],
        evaluate_func=evaluate,
        dataset_factory=datasets.Dataset.from_list,
        metric_objects=["m"],
    )
    samples = schema.EvaluationDataset.from_hf_dataset(seen["dataset"])
    assert "reference" in samples.features()  # what validate_required_columns reads
