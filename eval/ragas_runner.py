"""Optional RAGAS evaluation runner for DocRAG answers."""

from __future__ import annotations

import argparse
import copy
import importlib
import json
import os
import sys
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

DEFAULT_METRICS: tuple[str, ...] = (
    "faithfulness",
    "answer_relevancy",
    "context_precision",
    "context_recall",
)


# Metrics that compare against a reference answer (the dataset's ``reference`` or
# ``ground_truth``); RAGAS refuses the whole run when one is asked for without it.
NEEDS_REFERENCE: frozenset[str] = frozenset(
    {"context_precision", "context_recall", "context_entity_recall", "answer_correctness"}
)


def select_metrics(
    metric_names: Sequence[str], examples: Sequence[EvaluationExample]
) -> tuple[tuple[str, ...], list[str]]:
    """The metrics that can run on ``examples``, and a note per one left out: a dataset
    without reference answers (DocRAG's answer sets have none) failed every run of the
    default metric list with RAGAS's "requires the following additional columns"."""

    if any(example.reference for example in examples):
        return tuple(metric_names), []
    kept = tuple(name for name in metric_names if name not in NEEDS_REFERENCE)
    notes = [
        f"{name}: left out, the dataset has no reference answers"
        for name in metric_names
        if name in NEEDS_REFERENCE
    ]
    return kept, notes


def single_completion_judge(llm_model: str | None) -> bool:
    """Whether the judge takes only one completion per call: LiteLLM refuses ``n`` above
    1 for Ollama, which ``answer_relevancy`` asks for (``strictness``, 3 by default)."""

    return llm_model is not None and llm_model.split("/", 1)[0] in ("ollama", "ollama_chat")


class EvaluationDataError(ValueError):
    """Raised when an evaluation dataset is malformed."""


class RagasUnavailableError(RuntimeError):
    """Raised when optional RAGAS runtime dependencies are unavailable."""


@dataclass(frozen=True)
class EvaluationExample:
    """One single-turn RAG evaluation example."""

    question: str
    answer: str
    contexts: list[str]
    reference: str | None = None

    @classmethod
    def from_mapping(cls, data: Mapping[str, Any]) -> EvaluationExample:
        """Build an example from JSON-compatible data."""

        question = required_string(data, ("question", "user_input"))
        answer = required_string(data, ("answer", "response"))
        contexts = required_string_list(data, ("contexts", "retrieved_contexts"))
        reference = optional_string(data, ("reference", "ground_truth"))
        return cls(
            question=question,
            answer=answer,
            contexts=contexts,
            reference=reference,
        )

    def to_ragas_row(self) -> dict[str, Any]:
        """Return the single-turn RAGAS row shape."""

        row: dict[str, Any] = {
            "user_input": self.question,
            "response": self.answer,
            "retrieved_contexts": self.contexts,
        }
        if self.reference is not None:
            row["reference"] = self.reference
        return row


def load_examples(path: Path) -> list[EvaluationExample]:
    """Load evaluation examples from JSON or JSONL."""

    if path.suffix.lower() == ".jsonl":
        return load_jsonl_examples(path)
    if path.suffix.lower() == ".json":
        return load_json_examples(path)
    raise EvaluationDataError("Evaluation dataset must be a .json or .jsonl file.")


def _unscorable_answer_row(data: Mapping[str, Any]) -> bool:
    """A row ``eval.harness answer`` wrote for a question that failed (``error``), or
    that was answered from no passages: nothing for RAGAS to score. Only harness rows
    (they carry ``answer_status``) are skipped; a hand-written row still has to be
    complete."""

    if "answer_status" not in data:
        return False
    contexts = data.get("contexts")
    has_context = isinstance(contexts, list) and any(
        isinstance(item, str) and item.strip() for item in contexts
    )
    answer = data.get("answer")
    return (
        bool(data.get("error"))
        or not has_context
        or not (isinstance(answer, str) and answer.strip())
    )


def _note_skipped(skipped: int) -> None:
    if skipped:
        print(
            f"skipped {skipped} answer row(s) with an error or no context to score",
            file=sys.stderr,
        )


def load_jsonl_examples(path: Path) -> list[EvaluationExample]:
    """Load examples from newline-delimited JSON."""

    examples: list[EvaluationExample] = []
    skipped = 0
    for line_number, line in enumerate(path.read_text(encoding="utf-8").splitlines(), start=1):
        if not line.strip():
            continue
        try:
            data = json.loads(line)
        except json.JSONDecodeError as exc:
            raise EvaluationDataError(f"Invalid JSON on line {line_number}.") from exc
        if not isinstance(data, dict):
            raise EvaluationDataError(f"Line {line_number} must be a JSON object.")
        if _unscorable_answer_row(data):
            skipped += 1
            continue
        examples.append(EvaluationExample.from_mapping(data))
    _note_skipped(skipped)
    return require_examples(examples)


def load_json_examples(path: Path) -> list[EvaluationExample]:
    """Load examples from a JSON list or an object with an examples key."""

    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except json.JSONDecodeError as exc:
        raise EvaluationDataError("Evaluation dataset is not valid JSON.") from exc

    if isinstance(data, dict):
        data = data.get("examples")
    if not isinstance(data, list):
        raise EvaluationDataError("JSON evaluation dataset must be a list or contain examples.")

    examples: list[EvaluationExample] = []
    skipped = 0
    for index, item in enumerate(data, start=1):
        if not isinstance(item, dict):
            raise EvaluationDataError(f"Example {index} must be a JSON object.")
        if _unscorable_answer_row(item):
            skipped += 1
            continue
        examples.append(EvaluationExample.from_mapping(item))
    _note_skipped(skipped)
    return require_examples(examples)


def run_ragas_evaluation(
    examples: Sequence[EvaluationExample],
    *,
    metric_names: Sequence[str] = DEFAULT_METRICS,
    evaluate_func: Callable[..., Any] | None = None,
    dataset_factory: Callable[[list[dict[str, Any]]], Any] | None = None,
    metric_objects: Sequence[Any] | None = None,
    llm: Any | None = None,
    embeddings: Any | None = None,
    single_completion: bool = False,
) -> Any:
    """Run RAGAS evaluation on prepared examples.

    ``llm``/``embeddings`` are RAGAS wrappers (see ``load_judges``); None leaves RAGAS
    on its own default, which is OpenAI and needs OPENAI_API_KEY. ``single_completion``:
    the judge answers one completion per call (``single_completion_judge``).
    """

    rows = [example.to_ragas_row() for example in require_examples(list(examples))]
    # One with a reference first: ``datasets`` takes the columns from the first row, and
    # RAGAS the metrics it allows from the first sample. The rest keep their order.
    rows.sort(key=lambda row: "reference" not in row)

    if evaluate_func is None or dataset_factory is None or metric_objects is None:
        evaluate_func, dataset_factory, metric_objects = load_ragas_runtime(
            metric_names, single_completion=single_completion
        )

    dataset = dataset_factory(rows)
    judges: dict[str, Any] = {}
    if llm is not None:
        judges["llm"] = llm
    if embeddings is not None:
        judges["embeddings"] = embeddings
    return evaluate_func(
        dataset=dataset,
        metrics=list(metric_objects),
        raise_exceptions=False,
        show_progress=False,
        **judges,
    )


def load_judges(llm_model: str | None, embeddings: str | None) -> tuple[Any, Any]:
    """RAGAS judge wrappers: an LLM through LiteLLM, and optionally local embeddings.

    ``llm_model`` is any LiteLLM model string (``ollama_chat/qwen2.5``,
    ``gpt-4o-mini``), so scoring can stay on the machine. ``embeddings="fastembed"``
    uses the same local dense model DocRAG embeds with (``DENSE_EMBEDDING_MODEL``).
    """

    llm = None
    embedder = None
    try:
        if llm_model:
            from langchain_community.chat_models import ChatLiteLLM
            from ragas.llms import LangchainLLMWrapper

            llm = LangchainLLMWrapper(ChatLiteLLM(model=llm_model, temperature=0))
        if embeddings == "fastembed":
            from langchain_community.embeddings import FastEmbedEmbeddings
            from langchain_core.embeddings import Embeddings
            from ragas.embeddings import LangchainEmbeddingsWrapper

            from api.settings import AppSettings

            class NamedEmbeddings(Embeddings):
                """FastEmbedEmbeddings with ``model`` as its name: RAGAS records the
                wrapped object's ``model`` in a usage event that must be a string, and
                FastEmbedEmbeddings' is the loaded model, so every embedding call
                failed validation (answer_relevancy scored nothing)."""

                def __init__(self, name: str) -> None:
                    self.model = name
                    self._inner = FastEmbedEmbeddings(model_name=name)

                def embed_documents(self, texts: list[str]) -> list[list[float]]:
                    return self._inner.embed_documents(texts)

                def embed_query(self, text: str) -> list[float]:
                    return self._inner.embed_query(text)

            embedder = LangchainEmbeddingsWrapper(
                NamedEmbeddings(AppSettings().dense_embedding_model)
            )
    except ImportError as exc:
        raise RagasUnavailableError(
            "The judge wrappers need the eval extra (uv sync --extra eval)."
        ) from exc
    return llm, embedder


def all_scores_missing(payload: Mapping[str, Any]) -> bool:
    """True when RAGAS produced no usable score at all.

    ``raise_exceptions=False`` turns every failed judge call (no OPENAI_API_KEY, an
    unreachable model) into NaN, so a run that scored nothing looked like it worked.
    """

    rows = payload.get("rows")
    values: list[Any] = []
    if isinstance(rows, list):
        for row in rows:
            if isinstance(row, Mapping):
                values.extend(
                    value
                    for key, value in row.items()
                    if isinstance(value, int | float) and key not in ("index",)
                )
    else:
        values = [value for value in payload.values() if isinstance(value, int | float)]
    return not values or all(value != value for value in values)  # NaN != NaN


def metrics_without_scores(payload: Mapping[str, Any]) -> list[str]:
    """Metrics for which every score is NaN: that judge failed on every row.

    One metric can fail alone (``answer_relevancy`` without ``--embeddings`` needs OpenAI
    embeddings), and the run otherwise passed with a column of nothing.
    """

    rows = payload.get("rows")
    columns: dict[str, list[float]] = {}
    for row in rows if isinstance(rows, list) else [payload]:
        if not isinstance(row, Mapping):
            continue
        for key, value in row.items():
            if isinstance(value, int | float) and not isinstance(value, bool) and key != "index":
                columns.setdefault(key, []).append(value)
    return sorted(
        name for name, values in columns.items() if all(value != value for value in values)
    )


def nan_to_none(value: Any) -> Any:
    """``value`` with every NaN replaced by None, so the output is valid JSON (null)."""

    if isinstance(value, float) and value != value:
        return None
    if isinstance(value, Mapping):
        return {key: nan_to_none(item) for key, item in value.items()}
    if isinstance(value, list | tuple):
        return [nan_to_none(item) for item in value]
    return value


def load_ragas_runtime(
    metric_names: Sequence[str],
    *,
    single_completion: bool = False,
) -> tuple[Callable[..., Any], Callable[[list[dict[str, Any]]], Any], list[Any]]:
    """Lazy-load RAGAS, datasets, and requested metric objects."""

    try:
        datasets_module = importlib.import_module("datasets")
        ragas_module = importlib.import_module("ragas")
        metrics_module = importlib.import_module("ragas.metrics")
    except ImportError as exc:
        raise RagasUnavailableError(
            "RAGAS evaluation dependencies are not importable. "
            "Install the eval extra and verify the RAGAS/LangChain versions are compatible."
        ) from exc

    evaluate_func = getattr(ragas_module, "evaluate", None)
    dataset_class = getattr(datasets_module, "Dataset", None)
    if not callable(evaluate_func) or dataset_class is None:
        raise RagasUnavailableError("RAGAS runtime did not expose evaluate or Dataset.")

    metrics = []
    for metric_name in metric_names:
        try:
            metrics.append(
                one_completion_per_call(getattr(metrics_module, metric_name))
                if single_completion
                else getattr(metrics_module, metric_name)
            )
        except AttributeError as exc:
            raise RagasUnavailableError(f"Unknown RAGAS metric '{metric_name}'.") from exc

    return evaluate_func, dataset_class.from_list, metrics


def one_completion_per_call(metric: Any) -> Any:
    """``metric`` asking the judge for one completion per call: a copy with
    ``strictness`` 1 when it has more (``answer_relevancy`` generates that many
    questions in one call; the module's own instance is shared, so it is left alone)."""

    if int(getattr(metric, "strictness", 1) or 1) <= 1:
        return metric
    single = copy.copy(metric)
    single.strictness = 1
    return single


def result_to_jsonable(result: Any) -> dict[str, Any]:
    """Convert common RAGAS result objects into JSON-serializable data."""

    if isinstance(result, dict):
        return result

    to_dict = getattr(result, "to_dict", None)
    if callable(to_dict):
        converted = to_dict()
        if isinstance(converted, dict):
            return converted

    to_pandas = getattr(result, "to_pandas", None)
    if callable(to_pandas):
        dataframe = to_pandas()
        to_records = getattr(dataframe, "to_dict", None)
        if callable(to_records):
            return {"rows": to_records(orient="records")}

    return {"result": str(result)}


def parse_metric_names(raw_metrics: str) -> tuple[str, ...]:
    """Parse a comma-separated metric list."""

    metrics = tuple(metric.strip() for metric in raw_metrics.split(",") if metric.strip())
    if not metrics:
        raise EvaluationDataError("At least one metric must be requested.")
    return metrics


def required_string(data: Mapping[str, Any], keys: tuple[str, ...]) -> str:
    """Read a required non-empty string field from one of several aliases."""

    for key in keys:
        value = data.get(key)
        if isinstance(value, str) and value.strip():
            return value.strip()
    raise EvaluationDataError(f"Missing required string field '{keys[0]}'.")


def optional_string(data: Mapping[str, Any], keys: tuple[str, ...]) -> str | None:
    """Read an optional non-empty string field from one of several aliases."""

    for key in keys:
        value = data.get(key)
        if isinstance(value, str) and value.strip():
            return value.strip()
    return None


def required_string_list(data: Mapping[str, Any], keys: tuple[str, ...]) -> list[str]:
    """Read a required non-empty string list field from one of several aliases."""

    for key in keys:
        value = data.get(key)
        if isinstance(value, list):
            contexts = [item.strip() for item in value if isinstance(item, str) and item.strip()]
            if contexts:
                return contexts
    raise EvaluationDataError(f"Missing required string list field '{keys[0]}'.")


def require_examples(examples: list[EvaluationExample]) -> list[EvaluationExample]:
    """Require at least one evaluation example."""

    if not examples:
        raise EvaluationDataError("Evaluation dataset must contain at least one example.")
    return examples


def build_parser() -> argparse.ArgumentParser:
    """Build the CLI argument parser."""

    parser = argparse.ArgumentParser(description="Run optional RAGAS evaluation for DocRAG.")
    parser.add_argument("dataset", type=Path, help="Path to .json or .jsonl evaluation data.")
    parser.add_argument(
        "--metrics",
        default=",".join(DEFAULT_METRICS),
        help="Comma-separated RAGAS metric names.",
    )
    parser.add_argument("--output", type=Path, help="Optional JSON output path.")
    parser.add_argument(
        "--llm",
        help=(
            "LiteLLM model the metrics use as judge, e.g. ollama_chat/qwen2.5 (local) or "
            "gpt-4o-mini. Default: RAGAS's own OpenAI default, which needs OPENAI_API_KEY."
        ),
    )
    parser.add_argument(
        "--embeddings",
        choices=("fastembed",),
        help="Local embeddings for the metrics that need them (default: OpenAI's).",
    )
    parser.add_argument(
        "--validate-only",
        action="store_true",
        help=(
            "Load and shape-check the dataset and metric names without running RAGAS "
            "(no ragas/datasets import, no LLM calls) — a CI-safe smoke check that "
            "the shipped dataset stays loadable, independent of the optional eval extra."
        ),
    )
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    """CLI entrypoint."""

    parser = build_parser()
    args = parser.parse_args(argv)
    # RAGAS reports usage to its own servers unless told not to; an eval of a
    # self-hosted corpus shouldn't (set RAGAS_DO_NOT_TRACK=false to allow it).
    os.environ.setdefault("RAGAS_DO_NOT_TRACK", "true")

    if args.validate_only:
        try:
            examples = load_examples(args.dataset)
            metric_names = parse_metric_names(args.metrics)
        except EvaluationDataError as exc:
            print(f"error: {exc}", file=sys.stderr)
            return 2
        print(f"validated {len(examples)} examples, {len(metric_names)} metrics")
        return 0

    try:
        examples = load_examples(args.dataset)
        metric_names, notes = select_metrics(parse_metric_names(args.metrics), examples)
        for note in notes:
            print(note, file=sys.stderr)
        if not metric_names:
            raise EvaluationDataError("None of the metrics asked for can run on this dataset.")
        single = single_completion_judge(args.llm)
        if single and "answer_relevancy" in metric_names:
            print(
                "answer_relevancy: one generated question per answer (Ollama judge)",
                file=sys.stderr,
            )
        llm, embeddings = load_judges(args.llm, args.embeddings)
        result = run_ragas_evaluation(
            examples,
            metric_names=metric_names,
            llm=llm,
            embeddings=embeddings,
            single_completion=single,
        )
        payload = result_to_jsonable(result)
    except (EvaluationDataError, RagasUnavailableError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    if all_scores_missing(payload):
        print(
            "error: RAGAS returned no scores (every judge call failed). Without --llm it "
            "uses OpenAI and needs OPENAI_API_KEY; see the log above.",
            file=sys.stderr,
        )
        return 1
    unscored = metrics_without_scores(payload)
    if unscored:
        print(
            f"error: RAGAS returned no score for {', '.join(unscored)} (every judge call for "
            "it failed). Metrics that need embeddings use OpenAI's unless --embeddings "
            "fastembed is given; see the log above.",
            file=sys.stderr,
        )
        return 1

    output = json.dumps(nan_to_none(payload), indent=2, sort_keys=True, allow_nan=False)
    if args.output:
        args.output.write_text(f"{output}\n", encoding="utf-8")
    else:
        print(output)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
