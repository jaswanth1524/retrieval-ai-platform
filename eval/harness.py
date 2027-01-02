"""Live evaluation harness: drive the real pipeline over a labeled question set.

Two modes:

* ``retrieval`` — run retrieval exactly as the API does (``RagPipeline.retrieve``: query
  expansion when enabled, hybrid search, rerank, diversity filter) and score the ranked
  filenames / chunk_ids against labeled relevant sets (hit@k, recall@k, MRR). No LLM
  unless query expansion is on. ``--arm`` scores an earlier stage instead (``fused``,
  ``dense``, ``sparse``), so a change can be traced to the stage it helped or hurt.
  Optionally fails against a committed baseline for regression gating.
* ``answer`` — run the API's own answer path (``RagPipeline.answer``: condensing a
  follow-up with its ``history``, retrieval, prompt fitting, generation, the citation
  retry and ``answer_status``) and write ``{question, answer, contexts, reference}`` rows
  directly consumable by ``eval.ragas_runner`` for offline RAGAS scoring. Rows labeled
  with ``answer_contains`` are also scored on whether the answer states the fact — no
  judge LLM needed. Rows are saved as they finish, so ``--resume`` picks a crashed or
  interrupted run up where it stopped.
* ``validate`` — check a dataset's shape only (CI runs this; no Qdrant or models).

``eval/corpus/`` holds the documents the sample dataset is labeled against; ingest it
into a fresh collection before running against ``eval/baselines/``.

Both modes need a running Qdrant with an ingested corpus (and ``answer`` also an LLM).
CI's ``qdrant`` job runs ``retrieval`` on the handbook set against its committed
baseline; ``answer`` stays a local tool. The pipeline-driving functions take their
collaborators as parameters so tests can inject in-memory fakes.
"""

from __future__ import annotations

import argparse
import datetime
import json
import math
import os
import platform
import sys
import time
from collections.abc import Callable, Iterator, Mapping, Sequence
from contextlib import contextmanager
from dataclasses import dataclass, field
from pathlib import Path, PurePosixPath
from typing import Any

from api import passage_selection
from api.documents import CHUNKER_VERSION, SUPPORTED_EXTENSIONS
from api.generation import ChatGenerator, ChatMessage
from api.llm import GenerationError
from api.pipeline import RagPipeline, trace_model_name
from api.repository import _scope_filter
from api.reranking import Reranker
from api.retrieval import QueryEmbeddingProvider, embed_query, points_to_chunks
from api.settings import AppSettings, get_settings
from eval.answer_eval import AnswerRow as AnswerRow
from eval.answer_eval import _LastTrace as _LastTrace
from eval.answer_eval import _normalized
from eval.answer_eval import _prompt_contexts as _prompt_contexts
from eval.answer_eval import answer_for_question as answer_for_question
from eval.answer_eval import answer_metrics as answer_metrics
from eval.answer_eval import partial_path as partial_path
from eval.answer_eval import run_answer_eval as run_answer_eval
from eval.answer_eval import states_fact as states_fact
from eval.feedback_dataset import (
    FeedbackDataError,
    build_dataset,
    rows_from_export,
    rows_from_store,
    write_jsonl,
)
from eval.metrics import aggregate, baseline_shape_problems, compare_to_baseline, score_ranking

# 6 is MAX_CONTEXT_CHUNKS's default: hit@6 is what the model was given to read.
DEFAULT_KS: tuple[int, ...] = (1, 3, 5, 6, 8)
# reranked is what the API serves; the others score one earlier stage on its own.
# decomposed is reranked with QUERY_DECOMPOSITION_ENABLED on (a compound question
# searched as its parts: an LLM call per compound question), to measure it against.
ARMS: tuple[str, ...] = ("reranked", "fused", "dense", "sparse", "decomposed")


class _NoGenerator:
    """Stands in when no LLM is configured: retrieval needs one only for query expansion."""

    # GenerationError, as a provider that is down raises: the pipeline's expansion,
    # decomposition and condense steps fall back on it (a RuntimeError crashed the run).
    def complete(self, messages: Sequence[ChatMessage], settings: AppSettings) -> str:
        raise GenerationError("Query expansion needs an LLM; pass a generator.")

    def stream(self, messages: Sequence[ChatMessage], settings: AppSettings) -> Any:
        raise GenerationError("Query expansion needs an LLM; pass a generator.")


def _turns(history: Sequence[dict[str, str]]) -> list[ChatMessage]:
    return [
        {"role": "assistant" if m["role"] == "assistant" else "user", "content": m["content"]}
        for m in history
    ]


class HarnessDataError(ValueError):
    """Raised when a harness dataset is malformed."""


@dataclass(frozen=True)
class RetrievalExample:
    """One labeled retrieval-evaluation example."""

    question: str
    reference: str | None
    relevant_filenames: frozenset[str]
    relevant_chunk_ids: frozenset[str]
    # Text the right chunk contains (whitespace/case-insensitive). Resolved to chunk ids
    # against the indexed corpus at run time, so labels survive chunking changes that
    # would change every chunk id.
    relevant_passages: frozenset[str] = frozenset()
    # A question the corpus does not answer: scored on whether retrieval keeps nothing
    # (nothing clears RERANK_MIN_SCORE, so the answer is "not in your documents")
    # rather than on a ranking. Carries no relevance labels.
    expect_no_context: bool = False
    # Earlier turns of a conversation: the question is a follow-up ("and how long does
    # that take?"), rewritten into a standalone query before retrieval as the API does,
    # so the labels measure the rewriting too.
    history: tuple[dict[str, str], ...] = ()
    # Answer mode: the answer must state one of these (case/space-insensitive), e.g.
    # ["sixty euros", "60 euros"]. Scored as ``fact_hit_rate`` without a judge LLM.
    answer_contains: tuple[str, ...] = ()
    # A question about several things (a comparison): the answer must state one of
    # each group, e.g. [["sixty euros", "60 euros"], ["forty-five euros", "45 euros"]].
    answer_contains_all: tuple[tuple[str, ...], ...] = ()
    # The scope the question is asked in, as the API's ``filenames`` and ``tags``:
    # only those documents are searched (an empty set: the whole corpus).
    filenames: frozenset[str] = frozenset()
    tags: frozenset[str] = frozenset()
    # Answer mode: what the answer must NOT state (a superseded value, a figure from the
    # wrong policy). A number matches as a whole word ("30" is not in "300").
    answer_excludes: tuple[str, ...] = ()
    # Answer mode: a conversation. Rows with the same chain id are asked in file order,
    # each with the earlier ones' questions and the answers this run gave as history.
    chain: str | None = None
    # Answer mode: a summary instead of a question (summarize one of ``filenames``,
    # compare two, or a brief over several); ``question`` is its instruction.
    task: str | None = None

    @property
    def fact_groups(self) -> tuple[tuple[str, ...], ...]:
        """What the answer must state: one of each group (``answer_contains`` is one)."""

        if self.answer_contains_all:
            return self.answer_contains_all
        return (self.answer_contains,) if self.answer_contains else ()

    @property
    def labeled(self) -> bool:
        return bool(
            self.relevant_filenames
            or self.relevant_chunk_ids
            or self.relevant_passages
            or self.expect_no_context
        )


@dataclass(frozen=True)
class RankedResult:
    """The ranked identifiers a single retrieval run returned."""

    filenames: list[str]
    chunk_ids: list[str]
    # Nothing cleared RERANK_MIN_SCORE: the reranked arm returns the closest passages
    # (RERANK_FALLBACK_COUNT), which an answer is told match only weakly.
    below_min_score: bool = False
    # Wall time of the ranking (condense included for a follow-up), and the pipeline's
    # own stage timings when the arm ran it.
    total_ms: float = 0.0
    stages_ms: dict[str, float] = field(default_factory=dict)


class Collaborators:
    """The four pipeline seams the harness drives, built from settings for the CLI."""

    def __init__(self, settings: AppSettings) -> None:
        # Imported lazily so the module (and its CI unit tests) never pull in heavy
        # model/qdrant construction just to parse args or load a dataset.
        from api.embeddings import LocalEmbeddingProvider
        from api.generation import LiteLLMGenerator
        from api.qdrant_schema import make_qdrant_client
        from api.repository import VectorRepository
        from api.reranking import LocalCrossEncoderReranker

        self.settings = settings
        self.repository = VectorRepository(make_qdrant_client(settings))
        self.embedding_provider: QueryEmbeddingProvider = LocalEmbeddingProvider(settings)
        self.reranker: Reranker = LocalCrossEncoderReranker(settings)
        self.generator: ChatGenerator = LiteLLMGenerator(settings)


def _pipeline(
    repository: Any,
    embedding_provider: QueryEmbeddingProvider,
    reranker: Reranker,
    settings: AppSettings,
    generator: ChatGenerator | None,
) -> RagPipeline:
    return RagPipeline(
        repository=repository,
        embedding_provider=embedding_provider,
        reranker=reranker,
        generator=generator or _NoGenerator(),
        settings=settings,
    )


def rank_for_question(
    question: str,
    *,
    repository: Any,
    embedding_provider: QueryEmbeddingProvider,
    reranker: Reranker,
    settings: AppSettings,
    filenames: Sequence[str] | None = None,
    arm: str = "reranked",
    generator: ChatGenerator | None = None,
    history: Sequence[dict[str, str]] = (),
    tags: Sequence[str] | None = None,
) -> RankedResult:
    """The ranking one question gets from ``arm`` (default: what the API serves).

    With ``history`` the question is a follow-up: rewritten into a standalone query by
    the pipeline's own condense step first (needs ``generator``), and the raw follow-up
    searched next to the rewrite, as the API does."""

    started = time.monotonic()
    raw_question = question
    if history:
        pipeline = _pipeline(repository, embedding_provider, reranker, settings, generator)
        question = pipeline.retrieval_query(question, _turns(history))

    if arm in ("dense", "sparse"):
        embedding = embed_query(question, embedding_provider)
        # Scoped as the other arms are: unscoped, the legs were scored on a wider
        # corpus than the reranker, which skewed comparisons in the reranker's favour.
        scope = _scope_filter(filenames, tags)
        chunks = points_to_chunks(repository.search_leg(settings, embedding, arm, scope))
        return RankedResult(
            filenames=[chunk.filename for chunk in chunks],
            chunk_ids=[chunk.chunk_id for chunk in chunks],
            total_ms=(time.monotonic() - started) * 1000,
        )
    if arm not in ("reranked", "fused", "decomposed"):
        raise ValueError(f"Unknown arm '{arm}'; expected one of {', '.join(ARMS)}.")
    if arm == "decomposed":
        if generator is None:
            raise RuntimeError("The decomposed arm needs an LLM; pass a generator.")
        settings = settings.model_copy(update={"query_decomposition_enabled": True})
    phase = _pipeline(repository, embedding_provider, reranker, settings, generator).retrieve(
        question,
        filenames=filenames,
        tags=tags,
        also_search=raw_question if question != raw_question else None,
    )
    ranked = phase.fused_candidates if arm == "fused" else phase.context_chunks
    return RankedResult(
        filenames=[chunk.filename for chunk in ranked],
        chunk_ids=[chunk.chunk_id for chunk in ranked],
        below_min_score=arm in ("reranked", "decomposed") and phase.below_min_score,
        total_ms=(time.monotonic() - started) * 1000,
        stages_ms={
            "embed_ms": phase.embed_ms,
            "search_ms": phase.search_ms,
            "rerank_ms": phase.rerank_ms,
        },
    )


def scored_for_question(
    question: str,
    *,
    repository: Any,
    embedding_provider: QueryEmbeddingProvider,
    reranker: Reranker,
    settings: AppSettings,
    generator: ChatGenerator | None = None,
    history: Sequence[dict[str, str]] = (),
    filenames: Sequence[str] | None = None,
    tags: Sequence[str] | None = None,
) -> list[Any]:
    """Every candidate the cross-encoder scored for ``question``, best first — what
    ``harness sweep`` replays passage selection over (condensed first for a follow-up,
    as ``rank_for_question`` does)."""

    pipeline = _pipeline(repository, embedding_provider, reranker, settings, generator)
    query = question
    if history:
        query = pipeline.retrieval_query(question, _turns(history))
    phase = pipeline.retrieve(
        query,
        filenames=filenames,
        tags=tags,
        also_search=question if query != question else None,
    )
    return list(phase.scored_chunks)


def run_sweep(
    examples: Sequence[RetrievalExample],
    collaborators: Collaborators,
    grid: Mapping[str, Sequence[Any]],
    ks: Sequence[int],
    rank_by: str,
) -> dict[str, Any]:
    """Every combination of ``grid`` scored over one retrieval run, best first by
    ``rank_by`` (``level.metric``, e.g. ``chunk.mrr``); the server's current values are
    always one of the combinations."""

    from eval import sweep

    settings = collaborators.settings
    current = {name: getattr(settings, name) for name in grid}
    full_grid = {name: sorted({*values, current[name]}) for name, values in grid.items()}
    # Settings deciding which candidates are scored: a retrieval run per combination of
    # them; the rest replayed over each run's scored candidates.
    retrieval_grid = {k: v for k, v in full_grid.items() if k in sweep.RETRIEVAL_SWEEPABLE}
    replay_grid = {k: v for k, v in full_grid.items() if k not in sweep.RETRIEVAL_SWEEPABLE}
    passage_ids = resolve_passages(examples, collaborators.repository, settings)
    rows = []
    for retrieval_combo in sweep.combinations(retrieval_grid):
        run_settings = settings.model_copy(update=retrieval_combo)
        scored = [
            scored_for_question(
                example.question,
                history=example.history,
                repository=collaborators.repository,
                embedding_provider=collaborators.embedding_provider,
                reranker=collaborators.reranker,
                settings=run_settings,
                generator=getattr(collaborators, "generator", None),
                filenames=sorted(example.filenames) or None,
                tags=sorted(example.tags) or None,
            )
            for example in examples
        ]
        for replay_combo in sweep.combinations(replay_grid):
            combo = {**retrieval_combo, **replay_combo}
            rows.append(
                {
                    "settings": combo,
                    "current": combo == current,
                    "aggregate": sweep.score_combo(
                        examples, scored, passage_ids, run_settings, replay_combo, ks
                    ),
                }
            )

    def order(row: Mapping[str, Any]) -> tuple[float, float]:
        value = sweep.metric(row["aggregate"], rank_by)
        refusal = sweep.metric(row["aggregate"], "unanswerable.no_context_rate")
        return (-(value if value is not None else -1.0), -(refusal or 0.0))

    rows.sort(key=order)
    return {
        "fingerprint": settings_fingerprint(settings, "reranked"),
        "k_values": list(ks),
        "question_count": len(examples),
        "rank_by": rank_by,
        "rows": rows,
    }


def load_retrieval_dataset(path: Path) -> list[RetrievalExample]:
    """Load labeled retrieval examples from JSON (list / {examples}) or JSONL."""

    return [_example_from_mapping(item, index) for index, item in enumerate(_load_rows(path), 1)]


def _load_rows(path: Path) -> list[dict[str, Any]]:
    text = path.read_text(encoding="utf-8")
    suffix = path.suffix.lower()
    rows: list[Any]
    if suffix == ".jsonl":
        rows = []
        for line_number, line in enumerate(text.splitlines(), start=1):
            if not line.strip():
                continue
            try:
                rows.append(json.loads(line))
            except json.JSONDecodeError as exc:
                raise HarnessDataError(f"Invalid JSON on line {line_number}.") from exc
    elif suffix == ".json":
        try:
            parsed = json.loads(text)
        except json.JSONDecodeError as exc:
            raise HarnessDataError("Dataset is not valid JSON.") from exc
        if isinstance(parsed, dict):
            parsed = parsed.get("examples")
        if not isinstance(parsed, list):
            raise HarnessDataError("JSON dataset must be a list or contain an 'examples' list.")
        rows = parsed
    else:
        raise HarnessDataError("Dataset must be a .json or .jsonl file.")

    result = [row for row in rows if isinstance(row, dict)]
    if len(result) != len(rows):
        raise HarnessDataError("Every dataset row must be a JSON object.")
    if not result:
        raise HarnessDataError("Dataset must contain at least one example.")
    return result


def _example_from_mapping(data: dict[str, Any], index: int) -> RetrievalExample:
    question = data.get("question")
    if not isinstance(question, str) or not question.strip():
        raise HarnessDataError(f"Example {index}: 'question' must be a non-empty string.")
    reference = data.get("reference")
    if reference is not None and not isinstance(reference, str):
        raise HarnessDataError(f"Example {index}: 'reference' must be a string when present.")
    expect_no_context = data.get("expect_no_context", False)
    if not isinstance(expect_no_context, bool):
        raise HarnessDataError(f"Example {index}: 'expect_no_context' must be true or false.")
    example = RetrievalExample(
        question=question.strip(),
        reference=reference.strip() if isinstance(reference, str) and reference.strip() else None,
        relevant_filenames=_string_set(data.get("relevant_filenames"), index, "relevant_filenames"),
        relevant_chunk_ids=_string_set(data.get("relevant_chunk_ids"), index, "relevant_chunk_ids"),
        relevant_passages=_string_set(data.get("relevant_passages"), index, "relevant_passages"),
        expect_no_context=expect_no_context,
        history=_history(data.get("history"), index),
        answer_contains=tuple(
            sorted(_string_set(data.get("answer_contains"), index, "answer_contains"))
        ),
        answer_contains_all=_fact_groups(data.get("answer_contains_all"), index),
        filenames=_string_set(data.get("filenames"), index, "filenames"),
        tags=_string_set(data.get("tags"), index, "tags"),
        answer_excludes=tuple(
            sorted(_string_set(data.get("answer_excludes"), index, "answer_excludes"))
        ),
        chain=_optional_text(data.get("chain"), index, "chain"),
        task=_task(data.get("task"), index),
    )
    if example.chain and example.history:
        raise HarnessDataError(
            f"Example {index}: a 'chain' row's history is the chain's earlier rows; "
            "it can't also give 'history'."
        )
    if example.task and not example.filenames:
        raise HarnessDataError(
            f"Example {index}: a '{example.task}' task names its documents in 'filenames'."
        )
    if example.task and example.chain:
        raise HarnessDataError(f"Example {index}: a summary task can't be part of a chain.")
    if expect_no_context and example.fact_groups:
        raise HarnessDataError(
            f"Example {index}: an 'expect_no_context' question has no fact to state "
            "('answer_contains')."
        )
    if expect_no_context and (
        example.relevant_filenames or example.relevant_chunk_ids or example.relevant_passages
    ):
        raise HarnessDataError(
            f"Example {index}: an 'expect_no_context' question can't also name relevant "
            "files, chunks or passages."
        )
    return example


SUMMARY_TASKS = ("summarize", "compare", "brief")


def _optional_text(value: Any, index: int, field: str) -> str | None:
    if value is None:
        return None
    if not isinstance(value, str) or not value.strip():
        raise HarnessDataError(f"Example {index}: '{field}' must be a non-empty string.")
    return value.strip()


def _task(value: Any, index: int) -> str | None:
    if value is None:
        return None
    if value not in SUMMARY_TASKS:
        raise HarnessDataError(
            f"Example {index}: 'task' must be one of {', '.join(SUMMARY_TASKS)}."
        )
    return str(value)


def _fact_groups(value: Any, index: int) -> tuple[tuple[str, ...], ...]:
    if value is None:
        return ()
    if not isinstance(value, list) or not value:
        raise HarnessDataError(
            f"Example {index}: 'answer_contains_all' must be a non-empty list of lists."
        )
    return tuple(tuple(sorted(_string_set(group, index, "answer_contains_all"))) for group in value)


def _history(value: Any, index: int) -> tuple[dict[str, str], ...]:
    """A follow-up's earlier turns: [{"role": "user"|"assistant", "content": "..."}]."""

    if value is None:
        return ()
    if not isinstance(value, list) or not all(
        isinstance(m, dict)
        and m.get("role") in ("user", "assistant")
        and isinstance(m.get("content"), str)
        and m["content"].strip()
        for m in value
    ):
        raise HarnessDataError(
            f"Example {index}: 'history' must be a list of {{role: user|assistant, content}}."
        )
    return tuple({"role": m["role"], "content": m["content"]} for m in value)


def _string_set(value: Any, index: int, field: str) -> frozenset[str]:
    if value is None:
        return frozenset()
    if not isinstance(value, list) or not all(isinstance(item, str) for item in value):
        raise HarnessDataError(f"Example {index}: '{field}' must be a list of strings.")
    return frozenset(item.strip() for item in value if item.strip())


def settings_fingerprint(
    settings: AppSettings, arm: str, *, follow_ups: bool = False
) -> dict[str, Any]:
    """What a baseline was measured with, so a comparison can say what changed.

    ``follow_ups``: the dataset has rows with ``history``, whose retrieval query is the
    LLM's rewrite — so the model and the condense settings decide what is searched."""

    condense: dict[str, Any] = (
        {
            "llm_provider": settings.llm_provider,
            "llm_model": trace_model_name(settings),
            "conversation_condense_enabled": bool(settings.conversation_condense_enabled),
            "condense_max_tokens": int(settings.condense_max_tokens),
        }
        # The decomposed arm splits each question with the model too.
        if follow_ups or arm == "decomposed"
        else {}
    )
    # Named only while on, so a baseline recorded with them off compares as before.
    optional = {
        name: value
        for name, value in (
            ("source_page_ranges", bool(settings.source_page_ranges)),
            ("source_dates_in_prompt", bool(settings.source_dates_in_prompt)),
            ("answer_paraphrases", bool(settings.answer_paraphrases)),
            ("rerank_max_passage_chars", int(settings.rerank_max_passage_chars)),
            (
                "rerank_passage_window",
                "" if settings.rerank_passage_window == "head" else settings.rerank_passage_window,
            ),
            ("pdf_table_rows", bool(settings.pdf_table_rows)),
            ("ocr_min_confidence", float(settings.ocr_min_confidence)),
            ("ocr_reading_order", bool(settings.ocr_reading_order)),
            ("ocr_images_on_text_pages", bool(settings.ocr_images_on_text_pages)),
            ("archived_document_penalty", float(settings.archived_document_penalty)),
            ("rerank_dense_blend", float(settings.rerank_dense_blend)),
            (
                "rerank_dense_blend_below",
                float(settings.rerank_dense_blend_below) if settings.rerank_dense_blend else 0.0,
            ),
        )
        if value
    }
    return {
        **condense,
        **optional,
        "arm": arm,
        "embedding_model_tag": settings.embedding_model_tag,
        "sparse_embedding_model": settings.sparse_embedding_model,
        "reranker_model": settings.reranker_model,
        "chunker_version": CHUNKER_VERSION,
        "rerank_top_k": int(settings.rerank_top_k),
        "query_expansion_enabled": bool(settings.query_expansion_enabled),
        # A compound question searched as its parts (an LLM call) finds other passages.
        "query_decomposition_enabled": arm == "decomposed"
        or bool(settings.query_decomposition_enabled),
        "query_decomposition_max_parts": int(settings.query_decomposition_max_parts),
        **(
            {"insufficient_context_second_hop": True}
            if settings.insufficient_context_second_hop
            else {}
        ),
        # A second search for what the first one's best passage points to.
        **(
            {"multi_hop_retrieval": str(settings.multi_hop_retrieval)}
            if settings.multi_hop_retrieval != "off"
            else {}
        ),
        # Chunk ids (and so chunk-level scores) depend on these.
        "chunk_size_tokens": int(settings.chunk_size_tokens),
        "chunk_overlap_tokens": int(settings.chunk_overlap_tokens),
        "min_section_words": int(settings.min_section_words),
        # What ranks the results. int8 vs fp32 reranking reorders borderline questions
        # (the CI comment on the baseline's CPU says as much), and the rest decide which
        # candidates are scored, kept and shown.
        "reranker_onnx_file": settings.reranker_onnx_file,
        "rerank_candidates": int(settings.rerank_candidates),
        "rerank_min_score": float(settings.rerank_min_score),
        "rerank_fallback_count": int(settings.rerank_fallback_count),
        # Trims the kept passages relative to the best one (0 = off).
        "rerank_relative_floor": float(settings.rerank_relative_floor),
        "recency_boost_weight": float(settings.recency_boost_weight),
        "fused_top_n": int(settings.fused_top_n),
        "context_neighbor_radius": int(settings.context_neighbor_radius),
        # With a cap, adjacent passages are no longer dropped as duplicates of a kept one.
        "context_neighbor_max_chars": int(settings.context_neighbor_max_chars),
        "context_diversity_enabled": bool(settings.context_diversity_enabled),
        "context_diversity_max_similarity": float(settings.context_diversity_max_similarity),
        "dense_query_instruction": settings.dense_query_instruction,
        # Which candidates reach the reranker, and how they are fused.
        "rrf_k": int(settings.rrf_k),
        # int8 search re-scored against the originals: close to, not the same as, float32.
        "qdrant_quantization": settings.qdrant_quantization,
        "dense_retrieval_limit": int(settings.dense_retrieval_limit),
        "sparse_retrieval_limit": int(settings.sparse_retrieval_limit),
        "query_expansion_count": int(settings.query_expansion_count),
        # The int8 reranker quantizes activations per batch, so the batch size can move
        # borderline scores.
        "reranker_batch_size": int(settings.reranker_batch_size),
        # The multilingual profile's knobs: BM25's stemmer and the dense passage prefix
        # change every stored vector, and so every score.
        "sparse_language": settings.sparse_language,
        "dense_passage_prefix": settings.dense_passage_prefix,
        # Recorded, not enforced (metrics.baseline_shape_problems): amd64 and arm64 score
        # a borderline question differently, which explains a small drift.
        "platform_machine": platform.machine(),
    }


def run_retrieval_eval(
    examples: Sequence[RetrievalExample],
    collaborators: Collaborators | None,
    ks: Sequence[int],
    arm: str = "reranked",
    *,
    ranker: Callable[[RetrievalExample], RankedResult] | None = None,
    fingerprint: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Score every example's filename ranking (and chunk ranking when labeled).

    ``ranker`` ranks an example some other way than the local pipeline (``--server``:
    a running DocRAG's ``POST /search``); then ``fingerprint`` describes the run and
    passage labels can't be resolved (no repository), so only file and chunk-id labels
    count."""

    per_question: list[dict[str, Any]] = []
    filename_rows: list[dict[str, float]] = []
    chunk_rows: list[dict[str, float]] = []
    no_context_rows: list[dict[str, float]] = []
    latencies: list[float] = []
    # Filename and chunk scores by the format of the files a question is labelled with.
    by_format: dict[str, dict[str, list[dict[str, float]]]] = {}
    if ranker is None:
        assert collaborators is not None
        passage_ids = resolve_passages(examples, collaborators.repository, collaborators.settings)
    else:
        passage_ids = {}
    for index, example in enumerate(examples):
        if ranker is not None:
            ranked = ranker(example)
        else:
            assert collaborators is not None
            ranked = rank_for_question(
                example.question,
                history=example.history,
                repository=collaborators.repository,
                embedding_provider=collaborators.embedding_provider,
                reranker=collaborators.reranker,
                settings=collaborators.settings,
                arm=arm,
                generator=getattr(collaborators, "generator", None),
                filenames=sorted(example.filenames) or None,
                tags=sorted(example.tags) or None,
            )
        entry: dict[str, Any] = {
            "question": example.question,
            "latency_ms": {"total_ms": round(ranked.total_ms, 1)}
            | {name: round(value, 1) for name, value in ranked.stages_ms.items()},
        }
        latencies.append(ranked.total_ms)
        if example.expect_no_context:
            # Only the reranked arm applies RERANK_MIN_SCORE; the others always rank.
            # Passages below it (the answer fallback) don't count as found.
            kept_nothing = not ranked.chunk_ids or ranked.below_min_score
            entry["no_context"] = kept_nothing
            no_context_rows.append({"no_context_rate": 1.0 if kept_nothing else 0.0})
        formats = sorted(
            {PurePosixPath(name).suffix.lower() or "(none)" for name in example.relevant_filenames}
        )
        if formats:
            entry["formats"] = formats
        if example.relevant_filenames:
            file_scores = score_ranking(ranked.filenames, example.relevant_filenames, ks)
            entry["filename"] = file_scores
            filename_rows.append(file_scores)
            for suffix in formats:
                by_format.setdefault(suffix, {}).setdefault("filename", []).append(file_scores)
        relevant_chunks = example.relevant_chunk_ids | passage_ids.get(index, frozenset())
        if relevant_chunks:
            chunk_scores = score_ranking(ranked.chunk_ids, relevant_chunks, ks)
            entry["chunk"] = chunk_scores
            chunk_rows.append(chunk_scores)
            for suffix in formats:
                by_format.setdefault(suffix, {}).setdefault("chunk", []).append(chunk_scores)
        per_question.append(entry)

    levels = {"filename": aggregate(filename_rows), "chunk": aggregate(chunk_rows)}
    if no_context_rows:
        # Only with such questions, so a baseline from a dataset without them keeps its
        # shape.
        levels["unanswerable"] = aggregate(no_context_rows)
    if fingerprint is None:
        assert collaborators is not None
        fingerprint = settings_fingerprint(
            collaborators.settings, arm, follow_ups=any(e.history for e in examples)
        )
    result: dict[str, Any] = {
        "fingerprint": fingerprint,
        "k_values": list(ks),
        "question_count": len(examples),
        # How many questions each level's scores are over.
        "labelled": {
            level: len(rows)
            for level, rows in (
                ("filename", filename_rows),
                ("chunk", chunk_rows),
                ("unanswerable", no_context_rows),
            )
            if rows
        },
        "aggregate": levels,
        # Informational, never compared with a baseline: it depends on the machine.
        "latency_ms": latency_summary(latencies),
        "per_question": per_question,
    }
    if len(by_format) > 1:
        # A corpus of several formats (corpus_mixed): how each parser's documents rank.
        # Beside "aggregate", not in it, so baselines keep their shape and aren't judged
        # on it.
        result["by_format"] = {
            suffix: {
                level: aggregate(rows) | {"questions": float(len(rows))}
                for level, rows in sorted(levels_by.items())
            }
            for suffix, levels_by in sorted(by_format.items())
        }
    return result


def server_ranker(client: Any, top_k: int) -> Callable[[RetrievalExample], RankedResult]:
    """Rank an example with a running DocRAG's ``POST /search`` (``cli.client``): the
    deployment's own models, settings and corpus. A follow-up is sent with its history,
    which the server rewrites it with first, as the local mode does."""

    def rank(example: RetrievalExample) -> RankedResult:
        started = time.monotonic()
        response = client.search_response(
            example.question,
            filenames=sorted(example.filenames) or None,
            top_k=top_k,
            tags=sorted(example.tags) or None,
            history=list(example.history) or None,
        )
        results = response.get("results", [])
        return RankedResult(
            filenames=[str(item.get("filename")) for item in results],
            chunk_ids=[str(item.get("chunk_id")) for item in results],
            below_min_score=bool(response.get("weak_matches")),
            total_ms=(time.monotonic() - started) * 1000,
        )

    return rank


def latency_summary(values: Sequence[float]) -> dict[str, float]:
    """p50, p95 and the mean of per-question wall times (ms), nearest-rank."""

    if not values:
        return {}
    ordered = sorted(values)

    def percentile(share: float) -> float:
        rank = max(1, math.ceil(share * len(ordered)))
        return round(ordered[rank - 1], 1)

    return {
        "p50": percentile(0.5),
        "p95": percentile(0.95),
        "mean": round(sum(ordered) / len(ordered), 1),
    }


def resolve_passages(
    examples: Sequence[RetrievalExample], repository: Any, settings: AppSettings
) -> dict[int, frozenset[str]]:
    """Each example's ``relevant_passages``, as the ids of the chunks containing them.

    Keyed by the example's position (two rows may share a question). Looks only in the
    example's relevant files when it names any, and in every indexed file when it
    doesn't. A passage found in no chunk is a broken label (the text changed, or a typo)
    and fails the run rather than silently scoring that question as unlabeled.
    """

    wanted = [
        (index, example) for index, example in enumerate(examples) if example.relevant_passages
    ]
    if not wanted:
        return {}
    every_file = (
        frozenset(repository.filename_metadata(settings))
        if any(not example.relevant_filenames for _, example in wanted)
        else frozenset()
    )
    filenames = sorted(
        every_file | {name for _, example in wanted for name in example.relevant_filenames}
    )
    chunks: dict[str, list[tuple[str, str]]] = {
        name: [
            (str(payload.get("chunk_id", "")), _normalized(str(payload.get("text", ""))))
            for payload in repository.chunks_for_filename(settings, name)
        ]
        for name in filenames
    }
    resolved: dict[int, frozenset[str]] = {}
    for index, example in wanted:
        search = example.relevant_filenames or every_file
        ids: set[str] = set()
        for passage in example.relevant_passages:
            needle = _normalized(passage)
            found = {
                chunk_id
                for name in search
                for chunk_id, text in chunks.get(name, [])
                if needle in text
            }
            if not found:
                raise HarnessDataError(
                    f"Passage {passage!r} (question {example.question!r}) is in no indexed "
                    "chunk; ingest the corpus first, or fix the label."
                )
            ids |= found
        resolved[index] = frozenset(ids)
    return resolved


def build_parser() -> argparse.ArgumentParser:
    """Build the harness CLI parser."""

    parser = argparse.ArgumentParser(
        description="Live retrieval/answer evaluation harness for DocRAG (local, needs Qdrant)."
    )
    sub = parser.add_subparsers(dest="command", required=True)

    retrieval = sub.add_parser("retrieval", help="Score retrieval ranking against labels.")
    retrieval.add_argument("dataset", type=Path, help="Path to .json or .jsonl labeled dataset.")
    retrieval.add_argument(
        "--k",
        type=int,
        action="append",
        dest="ks",
        help="Cutoff for hit@k/recall@k (repeatable). Defaults to 1,3,5,6,8.",
    )
    retrieval.add_argument("--output", type=Path, help="Optional JSON results path.")
    retrieval.add_argument(
        "--arm",
        choices=ARMS,
        default="reranked",
        help="Stage to score: reranked (what the API serves, default), fused, dense, sparse.",
    )
    retrieval.add_argument(
        "--baseline", type=Path, help="Baseline results JSON to compare against."
    )
    retrieval.add_argument(
        "--server",
        metavar="URL",
        help="Score a running DocRAG through its POST /search instead of the local "
        "pipeline (no Qdrant or models here). Its fingerprint is the server's reported "
        "settings: a --baseline from another --server run with the same ones judges it.",
    )
    retrieval.add_argument(
        "--key-env",
        default="DOCRAG_API_KEY",
        help="--server: the environment variable holding its API key.",
    )
    retrieval.add_argument(
        "--workspace",
        help="--server: score this workspace (WORKSPACES_ENABLED) instead of the default.",
    )
    retrieval.add_argument(
        "--max-regression",
        type=float,
        default=0.05,
        help="Max allowed drop per metric vs baseline before failing (default 0.05).",
    )

    sweep_parser = sub.add_parser(
        "sweep",
        help="Score combinations of the passage-selection settings over one retrieval run.",
    )
    sweep_parser.add_argument("dataset", type=Path, help="Path to .json or .jsonl labeled dataset.")
    sweep_parser.add_argument(
        "--grid",
        nargs="+",
        required=True,
        metavar="NAME=V1,V2",
        help="Settings and the values to try, e.g. rerank_min_score=0.05,0.1,0.15 "
        "rerank_top_k=4,6 (the current value of each is always tried too).",
    )
    sweep_parser.add_argument(
        "--rank-by",
        default="chunk.mrr",
        help="level.metric to rank combinations by (default chunk.mrr; e.g. filename.hit@1).",
    )
    sweep_parser.add_argument(
        "--k", type=int, action="append", dest="ks", help="Cutoff for hit@k (repeatable)."
    )
    sweep_parser.add_argument("--output", type=Path, help="Optional JSON results path.")

    generate = sub.add_parser(
        "generate",
        help="Draft a labelled dataset: the LLM writes a question per sampled passage.",
    )
    generate.add_argument("--count", type=int, default=30, help="Passages to sample.")
    generate.add_argument("--seed", type=int, default=0, help="Sampling seed.")
    generate.add_argument("--output", type=Path, required=True, help="Dataset .jsonl to write.")

    queries = sub.add_parser(
        "from-queries",
        help="Draft a dataset from a server's query log (QUERY_LOG_ENABLED).",
    )
    queries.add_argument("--server", required=True, metavar="URL")
    queries.add_argument("--key-env", default="DOCRAG_API_KEY")
    queries.add_argument("--workspace")
    queries.add_argument("--limit", type=int, default=1000)
    queries.add_argument("--output", type=Path, required=True, help="Labelled rows (.jsonl).")
    queries.add_argument(
        "--review",
        type=Path,
        help="Rows to check by hand (.jsonl): unanswered questions drafted as "
        "expect_no_context, and answers that cited nothing with their documents as a draft.",
    )

    ingest = sub.add_parser("ingest", help="Index every document in a directory.")
    ingest.add_argument(
        "directory",
        type=Path,
        nargs="+",
        help="e.g. eval/corpus; several go into the same collection (a corpus plus distractors).",
    )

    validate = sub.add_parser("validate", help="Check a dataset's shape only (no Qdrant).")
    validate.add_argument(
        "datasets", type=Path, nargs="+", help="Paths to .json or .jsonl labeled datasets."
    )

    answer = sub.add_parser("answer", help="Generate answers for RAGAS scoring.")
    answer.add_argument("dataset", type=Path, help="Path to .json or .jsonl labeled dataset.")
    answer.add_argument("--output", type=Path, required=True, help="Answers JSON output path.")
    answer.add_argument(
        "--limit", type=int, default=0, help="Answer only the first N questions (0 = all)."
    )
    answer.add_argument(
        "--resume",
        action="store_true",
        help="Keep the rows a previous run of this dataset and output already saved "
        "(OUTPUT.partial.jsonl) and answer only the rest.",
    )
    recorded = answer.add_mutually_exclusive_group()
    recorded.add_argument(
        "--record", type=Path, help="Also append every model reply to this file (JSONL)."
    )
    recorded.add_argument(
        "--replay",
        type=Path,
        help="Answer every model call from a recording instead (no LLM); a call it "
        "doesn't hold makes that question an error row.",
    )
    answer.add_argument(
        "--baseline", type=Path, help="Fail when an answer metric is worse than this run's."
    )
    answer.add_argument(
        "--max-regression",
        type=float,
        default=0.0,
        help="How far a metric may fall short of --baseline (default 0).",
    )
    answer.add_argument("--provider", help="LLM_PROVIDER for this run (a model comparison).")
    answer.add_argument("--model", help="The model for --provider (LLM_MODEL, OPENAI_MODEL...).")

    from_run = sub.add_parser(
        "baseline-from", help="An answer run's fingerprint and metrics as its baseline."
    )
    from_run.add_argument("run", type=Path)
    from_run.add_argument("output", type=Path)

    table = sub.add_parser(
        "models", help="One table of several answer runs: facts, uncited, seconds, cost."
    )
    table.add_argument("runs", type=Path, nargs="+")

    calibrate = sub.add_parser(
        "calibrate", help="The rerank bar that best separates answerable questions."
    )
    calibrate.add_argument("datasets", type=Path, nargs="+")

    diff = sub.add_parser(
        "diff", help="List the questions that got better or worse between two runs (no Qdrant)."
    )
    diff.add_argument("before", type=Path, help="A retrieval result or answer run (JSON).")
    diff.add_argument("after", type=Path, help="The same command's output to compare.")
    diff.add_argument(
        "--fail-on-regression",
        action="store_true",
        help="Exit 1 when any question got worse.",
    )

    report = sub.add_parser("report", help="Write one run as a self-contained HTML page.")
    report.add_argument("run", type=Path, help="A retrieval result or answer run (JSON).")
    report.add_argument("--output", type=Path, required=True, help="The HTML file to write.")
    report.add_argument("--ragas", type=Path, help="ragas_runner output for the same answers.")
    report.add_argument("--diff", type=Path, dest="base", help="A base run to compare with.")
    report.add_argument("--title", help="Page title (default: the run's file name).")

    feedback = sub.add_parser(
        "from-feedback",
        help="Draft a labeled dataset from answer ratings (no Qdrant).",
    )
    source = feedback.add_mutually_exclusive_group(required=True)
    source.add_argument(
        "--store", type=Path, help="The feedback sqlite file (FEEDBACK_STORE_PATH)."
    )
    source.add_argument("--export", type=Path, help="A GET /export zip (its feedback.jsonl).")
    feedback.add_argument(
        "--output", type=Path, required=True, help="Labeled .jsonl from thumbs-up ratings."
    )
    feedback.add_argument(
        "--review", type=Path, help="Optional .jsonl of thumbs-down questions to label by hand."
    )
    scope = feedback.add_mutually_exclusive_group()
    scope.add_argument(
        "--workspace",
        default=None,
        help="With --store: only this workspace's ratings (default: the default workspace, "
        "''). An export holds one workspace already.",
    )
    scope.add_argument(
        "--all-workspaces",
        action="store_true",
        help="With --store: every workspace's ratings in one dataset.",
    )
    return parser


def dataset_from_feedback(args: argparse.Namespace) -> int:
    """``from-feedback``: write the draft dataset, then validate it like ``validate``."""

    if args.export and (args.workspace is not None or args.all_workspaces):
        # Silently ignored, it would read as "this workspace's ratings" when the
        # dataset holds whichever workspace the backup was taken from.
        print(
            "error: --workspace/--all-workspaces apply to --store only; an export holds the "
            "one workspace it was taken from",
            file=sys.stderr,
        )
        return 2
    # One corpus per dataset: the default workspace unless another (or all) is asked for.
    # Reading every workspace by default mixed labels from corpora the dataset is never
    # run against together.
    workspace = None if args.all_workspaces else (args.workspace or "")
    try:
        rows = (
            rows_from_store(args.store, workspace) if args.store else rows_from_export(args.export)
        )
        dataset = build_dataset(rows)
    except FeedbackDataError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    print(
        f"read {dataset.ratings_read} ratings: {len(dataset.examples)} labeled examples, "
        f"{len(dataset.review) - dataset.not_questions} rated-down questions to review "
        f"(skipped {dataset.citation_ratings} citation ratings, "
        f"{dataset.uncited} thumbs-up answers that cited nothing; "
        f"{dataset.not_questions} summary or follow-up ratings went to the review only)"
    )
    if args.review is not None:
        write_jsonl(args.review, dataset.review)
        print(f"wrote {len(dataset.review)} questions to review to {args.review}")
    if not dataset.examples:
        print("error: no thumbs-up answer with citations to label from", file=sys.stderr)
        return 2
    write_jsonl(args.output, dataset.examples)
    # The same check `validate` runs, so the file is known to load in `retrieval`.
    try:
        examples = load_retrieval_dataset(args.output)
    except HarnessDataError as exc:  # pragma: no cover - build_dataset writes valid rows
        print(f"error: {exc}", file=sys.stderr)
        return 2
    print(f"wrote {len(examples)} examples to {args.output}: OK")
    return 0


# The day local runs are made on, whatever the calendar says: which year a question is
# about the past of (``passage_selection.today``) must not move a score on 1 January.
EVAL_DAY = datetime.date(2026, 12, 31)


@contextmanager
def _on_eval_day() -> Iterator[None]:
    real = passage_selection.today
    passage_selection.today = lambda: EVAL_DAY
    try:
        yield
    finally:
        passage_selection.today = real


@_on_eval_day()
def main(argv: Sequence[str] | None = None) -> int:
    """CLI entrypoint. Returns non-zero on data errors or baseline regressions."""

    parser = build_parser()
    args = parser.parse_args(argv)

    if args.command == "ingest":
        settings = get_settings()
        for directory in args.directory:
            status = ingest_directory(directory, settings)
            if status:
                return status
        return 0
    if args.command == "from-feedback":
        return dataset_from_feedback(args)
    if args.command == "baseline-from":
        data = json.loads(args.run.read_text(encoding="utf-8"))
        baseline = {"fingerprint": data["fingerprint"], "metrics": data["metrics"]}
        # What ``answer_noise`` pairs the questions on, and no more: without the rows a
        # gate never said whether a drop is one question going the other way.
        kept = ("question", "fact_hit", "answer_status", "labelled", "error")
        rows = [{key: row[key] for key in kept if key in row} for row in data.get("examples", [])]
        if rows:
            baseline["examples"] = rows
        args.output.write_text(json.dumps(baseline, indent=2) + "\n", encoding="utf-8")
        return 0
    if args.command == "models":
        print(models_table(args.runs))
        return 0
    if args.command in ("diff", "report"):
        return compare_runs(args)
    if args.command == "generate":
        return generate_dataset(args)
    if args.command == "from-queries":
        return dataset_from_queries(args)

    if args.command == "validate":
        return validate_datasets(args.datasets)

    try:
        datasets = args.datasets if args.command == "calibrate" else [args.dataset]
        examples = [e for dataset in datasets for e in load_retrieval_dataset(dataset)]
    except (HarnessDataError, OSError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2

    if args.command == "retrieval" and args.server:
        if args.arm != "reranked":
            print("error: --arm is for a local run: a server searches one way", file=sys.stderr)
            return 2
        return _server_retrieval(args, examples)

    settings = get_settings()

    if args.command == "sweep":
        from eval import sweep

        try:
            grid = sweep.parse_grid(args.grid)
        except sweep.SweepGridError as exc:
            print(f"error: {exc}", file=sys.stderr)
            return 2
        ks = tuple(args.ks) if args.ks else DEFAULT_KS
        result = run_sweep(examples, Collaborators(settings), grid, ks, args.rank_by)
        print(sweep.format_table(result["rows"], args.rank_by))
        best = result["rows"][0]
        print("\nBest by " + args.rank_by + ":\n" + "\n".join(sweep.env_lines(best["settings"])))
        if args.output is not None:
            args.output.write_text(json.dumps(result, indent=2), encoding="utf-8")
        return 0

    if args.command == "retrieval":
        ks = tuple(args.ks) if args.ks else DEFAULT_KS
        try:
            results = run_retrieval_eval(examples, Collaborators(settings), ks, args.arm)
        except HarnessDataError as exc:
            print(f"error: {exc}", file=sys.stderr)
            return 2
        _emit(results, args.output)
        if args.baseline is not None:
            return _check_baseline(results, args.baseline, args.max_regression)
        return 0

    if args.command == "calibrate":
        return run_calibrate(examples, Collaborators(settings))

    # answer mode
    if args.limit > 0:
        examples = examples[: args.limit]
    settings = with_model(settings, args.provider, args.model)
    collaborators = Collaborators(settings)
    replay = None
    if args.replay is not None:
        from eval.replay import ReplayGenerator

        replay = ReplayGenerator(args.replay)
        collaborators.generator = replay
    elif args.record is not None:
        from eval.replay import RecordingGenerator

        if not args.resume:
            # A new recording: the replies of an earlier one would be kept beside
            # this one's (the last for a call wins, but stale ones would linger).
            args.record.parent.mkdir(parents=True, exist_ok=True)
            args.record.write_text("", encoding="utf-8")
        collaborators.generator = RecordingGenerator(collaborators.generator, args.record)
    code = run_answer_eval(examples, collaborators, args.output, resume=args.resume, replay=replay)
    if code or args.baseline is None:
        return code
    return _check_answer_baseline(args.output, args.baseline, args.max_regression)


_MODEL_SETTINGS = {
    "ollama": "llm_model",
    "openai": "openai_model",
    "anthropic": "anthropic_model",
    "openai_compatible": "openai_compatible_model",
}


def with_model(settings: AppSettings, provider: str | None, model: str | None) -> AppSettings:
    """``settings`` answering with ``provider``'s ``model`` (either may be left out)."""

    update: dict[str, Any] = {}
    if provider:
        if provider not in _MODEL_SETTINGS:
            raise SystemExit(f"error: unknown provider {provider!r}")
        update["llm_provider"] = provider
    if model:
        update[_MODEL_SETTINGS[provider or settings.llm_provider]] = model
    return settings.model_copy(update=update) if update else settings


def _check_answer_baseline(output: Path, baseline_path: Path, tolerance: float) -> int:
    from eval.replay import answer_regressions, answer_shape_problems

    try:
        current_run = json.loads(output.read_text(encoding="utf-8"))
        baseline_run = json.loads(baseline_path.read_text(encoding="utf-8"))
        metrics = current_run["metrics"]
        baseline = baseline_run["metrics"]
        current_print = dict(current_run.get("fingerprint") or {})
        baseline_print = dict(baseline_run.get("fingerprint") or {})
    except (OSError, ValueError, KeyError, TypeError) as exc:
        print(f"error: could not read the answer baseline: {exc}", file=sys.stderr)
        return 2
    if not baseline_print:
        # Nothing to compare the run's setup with: a model or setting change can't be
        # told from a regression.
        print(
            f"warning: {baseline_path} records no fingerprint; the run's setup is not "
            "checked against it (re-record the baseline to add one)",
            file=sys.stderr,
        )
    problems = answer_shape_problems(current_print, baseline_print) + answer_regressions(
        metrics, baseline, tolerance
    )
    for problem in problems:
        print(f"regression: {problem}", file=sys.stderr)
    # How much of each change is one or two questions going the other way.
    from eval.stats import answer_noise

    noise = answer_noise(
        list(current_run.get("examples") or []), list(baseline_run.get("examples") or [])
    )
    for name, (change, low, high) in sorted(noise.items()):
        if change == 0 and low == high == 0:
            continue
        verdict = "within noise" if low <= 0 <= high else "beyond noise"
        print(
            f"note: {name} {change:+.3f} (95% CI {low:+.3f}..{high:+.3f}, paired over the "
            f"same questions): {verdict}",
            file=sys.stderr,
        )
    return 1 if problems else 0


def run_calibrate(examples: Sequence[RetrievalExample], collaborators: Collaborators) -> int:
    """Each labeled question's best rerank score, then the bar that separates them."""

    from eval.calibrate import best_bar, judge

    settings = collaborators.settings
    pipeline = _pipeline(
        collaborators.repository,
        collaborators.embedding_provider,
        collaborators.reranker,
        settings,
        # The LLM as configured: query expansion and decomposition need it, as the API's
        # retrieval does, and a follow-up is rewritten with its history first.
        collaborators.generator,
    )
    answerable: list[float] = []
    unanswerable: list[float] = []
    for example in examples:
        if not example.labeled or example.task:
            continue
        question = example.question
        if example.history:
            question = pipeline.retrieval_query(question, _turns(example.history))
        phase = pipeline.retrieve(
            question,
            filenames=sorted(example.filenames) or None,
            tags=sorted(example.tags) or None,
            also_search=example.question if question != example.question else None,
        )
        scores = [c.rerank_score for c in phase.scored_chunks]
        top = max(scores, default=float("-inf"))
        (unanswerable if example.expect_no_context else answerable).append(top)
        print(f"{top:8.4f}  {'no  ' if example.expect_no_context else 'yes '} {example.question}")
    current = judge(float(settings.rerank_min_score), answerable, unanswerable)
    print(
        f"\n{len(answerable)} answerable, {len(unanswerable)} not. RERANK_MIN_SCORE="
        f"{current.bar}: {current.refused_answerable} answerable below it, "
        f"{current.answered_unanswerable} unanswerable above it."
    )
    suggested = best_bar(answerable, unanswerable)
    if suggested is None:
        print("A suggestion needs questions of both kinds (labels and expect_no_context).")
        return 0
    print(
        f"Best bar: {suggested.bar:.4f} ({suggested.refused_answerable} answerable below, "
        f"{suggested.answered_unanswerable} unanswerable above)."
    )
    return 0


def models_table(runs: Sequence[Path]) -> str:
    """One row per answer run: its model and how it did."""

    lines = [
        f"{'run':30} {'model':24} {'facts':>6} {'uncited':>8} {'unsupp.':>8} "
        f"{'sec/q':>6} {'cost $':>8}"
    ]
    for path in runs:
        data = json.loads(path.read_text(encoding="utf-8"))
        rows = data.get("examples", [])
        metrics = data.get("metrics", {})
        fingerprint = data.get("fingerprint", {})
        seconds = sum(r.get("seconds", 0.0) for r in rows) / max(len(rows), 1)
        cost = sum(r.get("cost_usd") or 0.0 for r in rows)
        model = f"{fingerprint.get('llm_provider', '?')}/{fingerprint.get('llm_model', '?')}"
        lines.append(
            f"{path.stem[:30]:30} {model[:24]:24} "
            f"{metrics.get('fact_hit_rate', float('nan')):6.2f} "
            f"{metrics.get('uncited_rate', float('nan')):8.2f} "
            f"{metrics.get('unsupported_claims_mean', float('nan')):8.2f} "
            f"{seconds:6.1f} {cost:8.4f}"
        )
    return "\n".join(lines)


def generate_dataset(args: argparse.Namespace) -> int:
    """``harness generate``: questions written from sampled passages, re-validated."""

    from eval.generate import generate_rows, sample_passages, write_jsonl

    settings = get_settings()
    collaborators = Collaborators(settings)
    passages = sample_passages(collaborators.repository, settings, args.count, args.seed)
    if not passages:
        print("error: no indexed passages to sample (ingest a corpus first)", file=sys.stderr)
        return 2
    rows, skipped = generate_rows(passages, collaborators.generator, settings)
    write_jsonl(args.output, rows)
    try:
        load_retrieval_dataset(args.output)
    except HarnessDataError as exc:
        print(f"error: the drafted dataset doesn't validate: {exc}", file=sys.stderr)
        return 1
    print(f"{len(rows)} questions written to {args.output} ({skipped} passages gave none)")
    return 0 if rows else 1


def dataset_from_queries(args: argparse.Namespace) -> int:
    """``harness from-queries``: a server's logged questions as a dataset draft."""

    from cli.client import DocragClient, DocragError
    from eval.generate import rows_from_queries, write_jsonl

    # "" and not None: without a key the client reads DOCRAG_API_KEY itself, and sent
    # that server's key to this one when --key-env named a variable that isn't set.
    key = os.environ.get(args.key_env, "")
    try:
        with DocragClient(args.server, key) as client:
            if args.workspace:
                client.use_workspace(args.workspace)
            logged = client.query_log(limit=args.limit)
    except DocragError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    labelled, review = rows_from_queries(logged)
    write_jsonl(args.output, labelled)
    if args.review is not None:
        write_jsonl(args.review, review)
    print(
        f"{len(labelled)} answered questions written to {args.output}; "
        f"{len(review)} to review" + (f" in {args.review}" if args.review else "")
    )
    return 0


def _server_retrieval(args: argparse.Namespace, examples: Sequence[RetrievalExample]) -> int:
    """``retrieval --server``: a deployment scored through its own search route."""

    from cli.client import DocragClient, DocragError

    ks = tuple(args.ks) if args.ks else DEFAULT_KS
    # "" and not None: without a key the client reads DOCRAG_API_KEY itself, and sent
    # that server's key to this one when --key-env named a variable that isn't set.
    key = os.environ.get(args.key_env, "")
    try:
        with DocragClient(args.server, key) as client:
            if args.workspace:
                client.use_workspace(args.workspace)
            fingerprint = server_fingerprint(client, args.server)
            results = run_retrieval_eval(
                examples,
                None,
                ks,
                ranker=server_ranker(client, max(ks)),
                fingerprint=fingerprint,
            )
    except DocragError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    unresolved = sum(
        1
        for example in examples
        if example.relevant_passages
        and not example.relevant_filenames
        and not example.relevant_chunk_ids
    )
    if unresolved:
        results["passage_labels_skipped"] = unresolved
    _emit(results, args.output)
    if args.baseline is not None:
        try:
            baseline = json.loads(args.baseline.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as exc:
            print(f"error: could not read baseline: {exc}", file=sys.stderr)
            return 2
        if not isinstance(baseline, dict) or "server_version" not in baseline.get(
            "fingerprint", {}
        ):
            print(
                "error: that baseline wasn't measured through a server (its settings "
                "fingerprint isn't one a server reports); compare runs with `harness "
                "diff` instead.",
                file=sys.stderr,
            )
            return 2
        return _check_baseline(results, args.baseline, args.max_regression)
    return 0


# The ranking settings a server's GET /config reports, recorded with a --server run so
# a baseline measured the same way can judge it (models, fusion, rerank limits).
SERVER_FINGERPRINT_FIELDS = (
    "dense_embedding_model",
    "sparse_embedding_model",
    "reranker_model",
    "embedding_model_tag",
    "rrf_k",
    "fused_top_n",
    "rerank_top_k",
    "rerank_min_score",
)


def server_fingerprint(client: Any, server: str) -> dict[str, Any]:
    """What a --server run measured: the server's ranking settings and version, and the
    workspace (its bar may be the workspace's own; /config reports the server's)."""

    config = client.config()
    fingerprint: dict[str, Any] = {
        "arm": "reranked",
        "server": server,
        "server_version": client.health().get("version"),
        "workspace": client.workspace or "default",
    }
    fingerprint.update((name, config[name]) for name in SERVER_FINGERPRINT_FIELDS if name in config)
    return fingerprint


def compare_runs(args: argparse.Namespace) -> int:
    """``diff`` and ``report``: read run files only (no Qdrant, no models)."""

    from eval.compare import RunFileError, diff_runs, format_diff, load_run, render_report

    try:
        if args.command == "diff":
            result = diff_runs(load_run(args.before), load_run(args.after))
            print(format_diff(result))
            return 1 if args.fail_on_regression and result.regressed else 0
        run = load_run(args.run)
        base = load_run(args.base) if args.base is not None else None
        page = render_report(run, title=args.title or args.run.name, ragas=args.ragas, base=base)
        args.output.write_text(page, encoding="utf-8")
    except (RunFileError, OSError, json.JSONDecodeError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    print(f"wrote {args.output}")
    return 0


def ingestible_files(directory: Path) -> tuple[list[Path], list[Path]]:
    """The files in ``directory`` the API could index (sorted), and the ones it skips.

    Without the filter a stray ``.DS_Store`` or README raised UnsupportedDocumentError
    and stopped the run halfway through the corpus.
    """

    files: list[Path] = []
    skipped: list[Path] = []
    for path in sorted(directory.iterdir()):
        if not path.is_file():
            continue
        ingestible = not path.name.startswith(".") and path.suffix.lower() in SUPPORTED_EXTENSIONS
        (files if ingestible else skipped).append(path)
    return files, skipped


def validate_datasets(datasets: Sequence[Path]) -> int:
    """Check each dataset's shape on its own; every bad one is named, not only the first."""

    status = 0
    for dataset in datasets:
        try:
            examples = load_retrieval_dataset(dataset)
        except (HarnessDataError, OSError) as exc:
            print(f"error: {dataset}: {exc}", file=sys.stderr)
            status = 2
            continue
        labeled = sum(1 for example in examples if example.labeled)
        verdict = "OK" if labeled else "nothing labeled"
        print(f"{dataset}: {len(examples)} examples, {labeled} labeled: {verdict}")
        status = status if labeled else 2
    return status


def ingest_directory(directory: Path, settings: AppSettings) -> int:
    """Index each file in ``directory`` (sorted) into the configured collection."""

    from api.chunking import make_token_counter
    from api.embeddings import LocalEmbeddingProvider
    from api.pipeline import IngestService
    from api.qdrant_schema import make_qdrant_client
    from api.repository import VectorRepository

    files, skipped = ingestible_files(directory)
    for path in skipped:
        print(f"skipped {path.name}: not a supported document type")
    if not files:
        print(f"error: no supported documents in {directory}", file=sys.stderr)
        return 2
    # Parsed here, not in a child process with a time limit: that guards a server against
    # strangers' files, and each child imported this harness again (1.5 s a document).
    settings = settings.model_copy(update={"parse_timeout_seconds": 0})
    service = IngestService(
        VectorRepository(make_qdrant_client(settings)),
        LocalEmbeddingProvider(settings),
        settings,
        make_token_counter(settings.dense_embedding_model),
    )
    stamps = upload_times(directory)
    for path in files:
        outcome = service.ingest(path.name, path.read_bytes(), uploaded_at=stamps.get(path.name))
        print(f"{outcome.filename}: {outcome.chunks_ingested} chunks")
    return 0


# A corpus may say when each of its documents was uploaded (a dotfile, so it is never
# ingested itself): {"policy.md": "2021-03-01", ...}. Documents it doesn't name are
# stamped with the time they are ingested, as an upload is.
UPLOAD_TIMES_FILE = ".uploaded_at.json"


def upload_times(directory: Path) -> dict[str, float]:
    """``directory``'s ``UPLOAD_TIMES_FILE`` as filename -> Unix seconds (UTC dates)."""

    path = directory / UPLOAD_TIMES_FILE
    if not path.is_file():
        return {}
    raw = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(raw, dict):
        raise ValueError(f"{path}: expected an object of filename -> ISO date")
    stamps: dict[str, float] = {}
    for name, value in raw.items():
        when = datetime.datetime.fromisoformat(str(value))
        if when.tzinfo is None:
            when = when.replace(tzinfo=datetime.UTC)
        stamps[str(name)] = when.timestamp()
    return stamps


def _emit(results: dict[str, Any], output: Path | None) -> None:
    payload = json.dumps(results, indent=2, sort_keys=True)
    if output is not None:
        output.write_text(payload + "\n", encoding="utf-8")
    else:
        print(payload)


def _check_baseline(results: dict[str, Any], baseline_path: Path, max_regression: float) -> int:
    try:
        baseline = json.loads(baseline_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        print(f"error: could not read baseline: {exc}", file=sys.stderr)
        return 2
    if not isinstance(baseline, dict):
        print("error: baseline is not a results object", file=sys.stderr)
        return 2
    # A baseline from a different dataset, cutoffs or stage compares nothing: every
    # mismatched metric used to be skipped and the gate passed on no evidence at all.
    problems = baseline_shape_problems(results, baseline)
    if problems:
        print("baseline is not comparable to this run:", file=sys.stderr)
        for message in problems:
            print(f"  {message}", file=sys.stderr)
        return 2
    changed = {
        key: (baseline.get("fingerprint", {}).get(key), value)
        for key, value in results.get("fingerprint", {}).items()
        if baseline.get("fingerprint", {}).get(key) != value
    }
    for key, (before, after) in changed.items():
        print(f"note: {key} changed since the baseline: {before!r} -> {after!r}")
    baseline_agg = baseline.get("aggregate", {})
    regressions: list[str] = []
    # Every level the baseline measured: "unanswerable" (no_context_rate) too, which a
    # fixed filename/chunk list let regress unnoticed.
    for level, metrics in baseline_agg.items():
        if not isinstance(metrics, dict):
            continue
        regressions.extend(
            f"{level}: {message}"
            for message in compare_to_baseline(
                results["aggregate"].get(level, {}),
                metrics,
                max_regression,
            )
        )
    if regressions:
        print("retrieval regressions vs baseline:", file=sys.stderr)
        for message in regressions:
            print(f"  {message}", file=sys.stderr)
        return 1
    print("no regressions vs baseline")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
