from __future__ import annotations

from collections.abc import Sequence
from pathlib import Path
from typing import Any
from uuid import NAMESPACE_URL, uuid5

import pytest
from qdrant_client import models

from api.embeddings import EmbeddedText
from api.settings import AppSettings
from eval.harness import (
    HarnessDataError,
    build_parser,
    load_retrieval_dataset,
    rank_for_question,
    run_retrieval_eval,
)
from tests.factories import make_test_settings


def make_settings(**overrides: Any) -> AppSettings:
    defaults: dict[str, Any] = {
        "qdrant_url": ":memory:",
        "embedding_model_tag": "test-embedding:v1",
        "qdrant_dense_vector_size": 3,  # the fake embedder's size
        "rerank_top_k": 3,
        "rerank_candidates": 10,
        "rerank_min_score": 0.0,
    }
    defaults.update(overrides)
    return make_test_settings(**defaults)


class FakeEmbeddingProvider:
    def embed_texts(self, texts: Sequence[str]) -> list[EmbeddedText]:
        sparse = models.SparseVector(indices=[1], values=[1.0])
        return [EmbeddedText(dense=[1.0, 0.0, 0.0], sparse=sparse) for _ in texts]


class FakeRepository:
    """Returns fixed scored points; ranking order is the reranker's job."""

    def __init__(self, points: list[models.ScoredPoint]) -> None:
        self._points = points

    def ensure_ready(self, settings: AppSettings) -> None:  # noqa: D401 - protocol stub
        return None

    def hybrid_search(
        self,
        settings: AppSettings,
        query_embedding: EmbeddedText,
        filenames: Sequence[str] | None = None,
        tags: Sequence[str] | None = None,
        **_: object,
    ) -> list[models.ScoredPoint]:
        return self._points

    def search_leg(
        self,
        settings: AppSettings,
        query_embedding: EmbeddedText,
        leg: str,
        query_filter: models.Filter | None = None,
    ) -> list[models.ScoredPoint]:
        # Dense sees the points in order, sparse reversed: the arms must differ.
        return self._points if leg == "dense" else list(reversed(self._points))

    def fetch_neighbors(self, settings: AppSettings, filename: str, ordinals: Any) -> list[Any]:
        return []


class FakeReranker:
    """Scores documents by their order in a preset chunk_id priority list."""

    def __init__(self, priority: list[str]) -> None:
        self._priority = priority

    def score(self, query: str, documents: Sequence[str]) -> list[float]:
        # Higher score for earlier-priority text; documents are the chunk texts behind
        # their "filename › section" prefix.
        texts = [doc.split("\n", 1)[-1] for doc in documents]
        return [
            float(len(self._priority) - self._priority.index(text))
            if text in self._priority
            else 0.0
            for text in texts
        ]


def _point(chunk_id: str, filename: str, ordinal: int | None = None) -> models.ScoredPoint:
    return models.ScoredPoint(
        id=str(uuid5(NAMESPACE_URL, chunk_id)),
        version=0,
        score=1.0,
        payload={
            "filename": filename,
            "page": 1,
            "section": "Body",
            "chunk_id": chunk_id,
            "text": chunk_id,  # text == chunk_id so the fake reranker can key on it
            # Distinct by default, so the diversity filter sees no neighbours.
            "chunk_ordinal": ordinal if ordinal is not None else 10 * int(chunk_id[1:]),
        },
    )


def test_rank_for_question_returns_reranked_order() -> None:
    points = [_point("c1", "a.md"), _point("c2", "b.md"), _point("c3", "a.md")]
    result = rank_for_question(
        "q",
        repository=FakeRepository(points),
        embedding_provider=FakeEmbeddingProvider(),
        reranker=FakeReranker(["c3", "c1", "c2"]),
        settings=make_settings(),
    )
    assert result.chunk_ids == ["c3", "c1", "c2"]
    assert result.filenames == ["a.md", "a.md", "b.md"]


def test_run_retrieval_eval_scores_against_labels() -> None:
    from eval.harness import Collaborators, RetrievalExample

    points = [_point("c1", "a.md"), _point("c2", "b.md")]

    class FakeCollaborators(Collaborators):
        def __init__(self) -> None:  # bypass heavy real construction
            self.settings = make_settings()
            self.repository = FakeRepository(points)
            self.embedding_provider = FakeEmbeddingProvider()
            self.reranker = FakeReranker(["c1", "c2"])
            self.generator = None  # type: ignore[assignment]

    examples = [
        RetrievalExample(
            question="q",
            reference=None,
            relevant_filenames=frozenset({"a.md"}),
            relevant_chunk_ids=frozenset(),
        )
    ]
    results = run_retrieval_eval(examples, FakeCollaborators(), ks=(1,))
    assert results["question_count"] == 1
    assert results["aggregate"]["filename"]["hit@1"] == 1.0
    assert results["aggregate"]["chunk"] == {}  # no chunk labels supplied


def test_a_run_over_several_formats_is_broken_down_by_format() -> None:
    from eval.harness import Collaborators, RetrievalExample

    points = [_point("c1", "a.pdf"), _point("c2", "b.docx")]

    class FakeCollaborators(Collaborators):
        def __init__(self) -> None:  # bypass heavy real construction
            self.settings = make_settings()
            self.repository = FakeRepository(points)
            self.embedding_provider = FakeEmbeddingProvider()
            self.reranker = FakeReranker(["c1", "c2"])
            self.generator = None  # type: ignore[assignment]

    def example(question: str, filename: str) -> RetrievalExample:
        return RetrievalExample(
            question=question,
            reference=None,
            relevant_filenames=frozenset({filename}),
            relevant_chunk_ids=frozenset(),
        )

    results = run_retrieval_eval(
        [example("q1", "a.pdf"), example("q2", "b.docx")], FakeCollaborators(), ks=(1,)
    )
    assert results["by_format"][".pdf"]["filename"]["hit@1"] == 1.0
    assert results["by_format"][".docx"]["filename"]["hit@1"] == 0.0
    assert results["by_format"][".docx"]["filename"]["questions"] == 1.0
    assert results["per_question"][0]["formats"] == [".pdf"]
    # One format only: no breakdown (a single-format baseline keeps its shape).
    single = run_retrieval_eval([example("q1", "a.pdf")], FakeCollaborators(), ks=(1,))
    assert "by_format" not in single


def test_load_retrieval_dataset_reads_jsonl(tmp_path: Path) -> None:
    path = tmp_path / "d.jsonl"
    path.write_text(
        '{"question": "q1", "relevant_filenames": ["a.md"]}\n'
        '{"question": "q2", "reference": "r", "relevant_chunk_ids": ["c1"]}\n',
        encoding="utf-8",
    )
    examples = load_retrieval_dataset(path)
    assert len(examples) == 2
    assert examples[0].relevant_filenames == frozenset({"a.md"})
    assert examples[1].reference == "r"
    assert examples[1].relevant_chunk_ids == frozenset({"c1"})


def test_load_retrieval_dataset_rejects_missing_question(tmp_path: Path) -> None:
    path = tmp_path / "bad.jsonl"
    path.write_text('{"relevant_filenames": ["a.md"]}\n', encoding="utf-8")
    with pytest.raises(HarnessDataError, match="question"):
        load_retrieval_dataset(path)


def test_load_retrieval_dataset_rejects_empty(tmp_path: Path) -> None:
    path = tmp_path / "empty.jsonl"
    path.write_text("\n", encoding="utf-8")
    with pytest.raises(HarnessDataError, match="at least one"):
        load_retrieval_dataset(path)


def test_parser_requires_subcommand() -> None:
    parser = build_parser()
    with pytest.raises(SystemExit):
        parser.parse_args([])


def test_parser_retrieval_defaults() -> None:
    parser = build_parser()
    args = parser.parse_args(["retrieval", "data.jsonl"])
    assert args.command == "retrieval"
    assert args.max_regression == 0.05
    assert args.ks is None


def test_rank_for_question_applies_the_diversity_filter_like_the_api() -> None:
    """The harness used to score rerank output directly, so a regression in the
    near-duplicate filter the API applies next was invisible to it."""

    points = [_point("c1", "a.md", ordinal=4), _point("c2", "a.md", ordinal=5)]
    result = rank_for_question(
        "q",
        repository=FakeRepository(points),
        embedding_provider=FakeEmbeddingProvider(),
        reranker=FakeReranker(["c1", "c2"]),
        settings=make_settings(),
    )
    # c2 is c1's ordinal neighbour in the same file: the API keeps one of them.
    assert result.chunk_ids == ["c1"]


def test_each_arm_scores_its_own_stage() -> None:
    points = [_point("c1", "a.md"), _point("c2", "b.md"), _point("c3", "a.md")]

    def run(arm: str) -> list[str]:
        return rank_for_question(
            "q",
            repository=FakeRepository(points),
            embedding_provider=FakeEmbeddingProvider(),
            reranker=FakeReranker(["c3", "c1", "c2"]),
            settings=make_settings(),
            arm=arm,
        ).chunk_ids

    assert run("reranked") == ["c3", "c1", "c2"]
    assert run("fused") == ["c1", "c2", "c3"]
    assert run("dense") == ["c1", "c2", "c3"]
    assert run("sparse") == ["c3", "c2", "c1"]
    with pytest.raises(ValueError, match="Unknown arm"):
        run("bogus")


def test_baseline_checks_refuse_a_run_they_cannot_compare() -> None:
    from eval.metrics import baseline_shape_problems

    baseline = {
        "k_values": [1, 3],
        "question_count": 5,
        "fingerprint": {"arm": "reranked"},
        "aggregate": {"filename": {"hit@1": 0.8}, "chunk": {}},
    }
    same = {**baseline, "aggregate": {"filename": {"hit@1": 0.7}, "chunk": {}}}

    assert baseline_shape_problems(same, baseline) == []
    assert baseline_shape_problems({**same, "k_values": [5]}, baseline)
    assert baseline_shape_problems({**same, "question_count": 4}, baseline)
    assert baseline_shape_problems({**same, "fingerprint": {"arm": "dense"}}, baseline)
    # A setting that ranks results, changed since the baseline: refused, not just noted.
    measured = {**baseline, "fingerprint": {"arm": "reranked", "reranker_onnx_file": "auto"}}
    int8 = {**same, "fingerprint": {"arm": "reranked", "reranker_onnx_file": "auto"}}
    fp32 = {**same, "fingerprint": {"arm": "reranked", "reranker_onnx_file": ""}}
    assert baseline_shape_problems(int8, measured) == []
    assert "reranker_onnx_file differs" in baseline_shape_problems(fp32, measured)[0]
    # A key the older baseline never recorded is only a note.
    assert baseline_shape_problems(int8, baseline) == []
    # So is the machine: recorded to explain a drift, never a refusal.
    on_amd64 = {**baseline, "fingerprint": {"arm": "reranked", "platform_machine": "x86_64"}}
    on_arm64 = {**same, "fingerprint": {"arm": "reranked", "platform_machine": "arm64"}}
    assert baseline_shape_problems(on_arm64, on_amd64) == []
    unlabeled = {**same, "aggregate": {"filename": {}, "chunk": {}}}
    assert "no metric" in baseline_shape_problems(unlabeled, baseline)[0]


def test_validate_checks_a_dataset_without_a_database(tmp_path: Path) -> None:
    from eval.harness import main

    labeled = tmp_path / "labeled.jsonl"
    labeled.write_text('{"question": "q", "relevant_filenames": ["a.md"]}\n')
    unlabeled = tmp_path / "unlabeled.jsonl"
    unlabeled.write_text('{"question": "q"}\n')

    assert main(["validate", str(labeled)]) == 0
    assert main(["validate", str(unlabeled)]) == 2
    assert main(["validate", "eval/datasets/retrieval_eval.sample.jsonl"]) == 0


def test_validate_checks_several_datasets_each_on_its_own(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    from eval.harness import main

    good, unlabeled, broken = (tmp_path / f"{n}.jsonl" for n in ("good", "unlabeled", "broken"))
    good.write_text('{"question": "q", "relevant_filenames": ["a.md"]}\n')
    unlabeled.write_text('{"question": "q"}\n')
    broken.write_text("{not json\n")

    assert main(["validate", str(good), str(good)]) == 0
    # A good set beside a bad one doesn't hide it, wherever it stands.
    assert main(["validate", str(unlabeled), str(good)]) == 2
    capsys.readouterr()
    missing = tmp_path / "missing.jsonl"
    assert main(["validate", str(missing), str(broken), str(unlabeled), str(good)]) == 2
    said = capsys.readouterr()
    assert "broken.jsonl" in said.err and "missing.jsonl" in said.err
    assert "unlabeled.jsonl: 1 examples, 0 labeled: nothing labeled" in said.out
    assert "good.jsonl: 1 examples, 1 labeled: OK" in said.out


class PassageRepository(FakeRepository):
    """Adds the payload reads passage resolution uses."""

    def chunks_for_filename(self, settings: AppSettings, filename: str) -> list[dict[str, Any]]:
        return [
            dict(point.payload or {})
            for point in self._points
            if (point.payload or {}).get("filename") == filename
        ]

    def filename_metadata(self, settings: AppSettings) -> dict[str, Any]:
        return {(p.payload or {})["filename"]: None for p in self._points}


def test_passages_resolve_to_the_chunks_containing_them_and_are_scored() -> None:
    from eval.harness import Collaborators, RetrievalExample

    points = [_point("c1", "a.md"), _point("c2", "b.md")]

    class FakeCollaborators(Collaborators):
        def __init__(self) -> None:
            self.settings = make_settings()
            self.repository = PassageRepository(points)
            self.embedding_provider = FakeEmbeddingProvider()
            self.reranker = FakeReranker(["c2", "c1"])
            self.generator = None  # type: ignore[assignment]

    examples = [
        RetrievalExample(
            question="q",
            reference=None,
            relevant_filenames=frozenset({"a.md"}),
            relevant_chunk_ids=frozenset(),
            relevant_passages=frozenset({"  C1 "}),
        )
    ]
    results = run_retrieval_eval(examples, FakeCollaborators(), ks=(1, 2))

    # c1 is the labeled chunk, ranked second behind c2.
    assert results["aggregate"]["chunk"]["hit@1"] == 0.0
    assert results["aggregate"]["chunk"]["hit@2"] == 1.0


def test_a_passage_in_no_chunk_fails_the_run() -> None:
    from eval.harness import resolve_passages

    example = load_retrieval_dataset_from([{"question": "q", "relevant_passages": ["nowhere"]}])
    with pytest.raises(HarnessDataError, match="in no indexed chunk"):
        resolve_passages(example, PassageRepository([_point("c1", "a.md")]), make_settings())


def test_a_passage_only_row_searches_every_file_even_when_other_rows_name_files() -> None:
    from eval.harness import resolve_passages

    examples = load_retrieval_dataset_from(
        [
            {"question": "q", "relevant_filenames": ["a.md"]},
            {"question": "q", "relevant_passages": ["c2"]},
            {"question": "named", "relevant_filenames": ["a.md"], "relevant_passages": ["c1"]},
        ]
    )
    repository = PassageRepository([_point("c1", "a.md"), _point("c2", "b.md")])

    # Row 2 names no file, so b.md is searched although only a.md is named elsewhere;
    # results are keyed by position, so the duplicate question text doesn't collide.
    assert resolve_passages(examples, repository, make_settings()) == {
        1: frozenset({"c2"}),
        2: frozenset({"c1"}),
    }


def load_retrieval_dataset_from(rows: list[dict[str, Any]]) -> list[Any]:
    from eval.harness import _example_from_mapping

    return [_example_from_mapping(row, index) for index, row in enumerate(rows, 1)]


def test_ingest_skips_dotfiles_and_unsupported_types(tmp_path: Path) -> None:
    from eval.harness import ingestible_files

    for name in ("b.md", "a.TXT", ".DS_Store", "notes.xyz", ".hidden.md"):
        (tmp_path / name).write_text("x")
    (tmp_path / "sub").mkdir()

    files, skipped = ingestible_files(tmp_path)

    assert [path.name for path in files] == ["a.TXT", "b.md"]
    assert [path.name for path in skipped] == [".DS_Store", ".hidden.md", "notes.xyz"]


def test_the_fingerprint_records_every_setting_that_moves_the_ranking() -> None:
    from eval.harness import settings_fingerprint
    from tests.factories import make_test_settings

    fingerprint = settings_fingerprint(make_test_settings(), "reranked")

    for key in (
        "rrf_k",
        "dense_retrieval_limit",
        "sparse_retrieval_limit",
        "query_expansion_count",
        "reranker_batch_size",
        "platform_machine",
        "rerank_relative_floor",
    ):
        assert key in fingerprint


def test_unanswerable_questions_are_scored_on_keeping_nothing(tmp_path: Path) -> None:
    from eval.harness import Collaborators, RetrievalExample, settings_fingerprint

    points = [_point("c1", "a.md")]

    class FakeCollaborators(Collaborators):
        def __init__(self, min_score: float) -> None:
            self.settings = make_settings(rerank_min_score=min_score)
            self.repository = FakeRepository(points)
            self.embedding_provider = FakeEmbeddingProvider()
            # c1 scores 0 raw (0.5 once normalized): below a 0.9 floor.
            self.reranker = FakeReranker(["other"])
            self.generator = None  # type: ignore[assignment]

    examples = [
        RetrievalExample(
            question="off topic",
            reference=None,
            relevant_filenames=frozenset(),
            relevant_chunk_ids=frozenset(),
            expect_no_context=True,
        )
    ]
    kept_nothing = run_retrieval_eval(examples, FakeCollaborators(0.9), ks=(1,))
    assert kept_nothing["aggregate"]["unanswerable"] == {"no_context_rate": 1.0}
    assert kept_nothing["per_question"][0]["no_context"] is True
    kept_something = run_retrieval_eval(examples, FakeCollaborators(0.0), ks=(1,))
    assert kept_something["aggregate"]["unanswerable"] == {"no_context_rate": 0.0}
    # The multilingual knobs are part of what a baseline was measured with.
    fingerprint = settings_fingerprint(make_settings(), "reranked")
    assert fingerprint["sparse_language"] == "english"
    assert fingerprint["dense_passage_prefix"] == ""

    path = tmp_path / "d.jsonl"
    path.write_text('{"question": "q", "expect_no_context": true}\n', encoding="utf-8")
    assert load_retrieval_dataset(path)[0].labeled
    path.write_text(
        '{"question": "q", "expect_no_context": true, "relevant_filenames": ["a.md"]}\n',
        encoding="utf-8",
    )
    with pytest.raises(HarnessDataError, match="expect_no_context"):
        load_retrieval_dataset(path)
    path.write_text('{"question": "q", "expect_no_context": "yes"}\n', encoding="utf-8")
    with pytest.raises(HarnessDataError, match="true or false"):
        load_retrieval_dataset(path)


def test_a_follow_up_is_retrieved_with_its_rewritten_query() -> None:
    from eval.harness import RetrievalExample

    points = [_point("c1", "a.md"), _point("c2", "b.md")]
    seen: list[str] = []

    class Rewriter:
        def complete(self, messages: Any, settings: Any) -> str:
            return "standalone question about c2"

        def stream(self, messages: Any, settings: Any) -> Any:
            yield ""

    class RecordingReranker(FakeReranker):
        def score(self, query: str, documents: Sequence[str]) -> list[float]:
            seen.append(query)
            return super().score(query, documents)

    rank_for_question(
        "And that one?",
        repository=FakeRepository(points),
        embedding_provider=FakeEmbeddingProvider(),
        reranker=RecordingReranker(["c2", "c1"]),
        settings=make_settings(),
        generator=Rewriter(),
        history=({"role": "user", "content": "Tell me about c2"},),
    )
    assert seen == ["standalone question about c2"]
    example = RetrievalExample(
        question="q", reference=None, relevant_filenames=frozenset(), relevant_chunk_ids=frozenset()
    )
    assert example.history == ()


def test_history_in_a_dataset_is_validated(tmp_path: Path) -> None:
    path = tmp_path / "d.jsonl"
    path.write_text(
        '{"question": "q", "history": [{"role": "user", "content": "earlier"}], '
        '"relevant_filenames": ["a.md"]}\n',
        encoding="utf-8",
    )
    assert load_retrieval_dataset(path)[0].history == ({"role": "user", "content": "earlier"},)
    path.write_text('{"question": "q", "history": [{"role": "bot"}]}\n', encoding="utf-8")
    with pytest.raises(HarnessDataError, match="history"):
        load_retrieval_dataset(path)


def test_answer_metrics_measure_grounding() -> None:
    from eval.harness import AnswerRow, RetrievalExample, answer_metrics

    def example(files: set[str], no_context: bool = False) -> RetrievalExample:
        return RetrievalExample(
            question="q",
            reference=None,
            relevant_filenames=frozenset(files),
            relevant_chunk_ids=frozenset(),
            expect_no_context=no_context,
        )

    def row(cited: list[str], status: str) -> AnswerRow:
        return AnswerRow("q", "a", ["c"], None, cited_filenames=cited, answer_status=status)

    metrics = answer_metrics(
        [example({"a.md"}), example({"b.md"}), example(set(), no_context=True)],
        [row(["a.md"], "answered"), row(["c.md"], "uncited"), row([], "no_context")],
    )
    assert metrics == {
        "cited_relevant_rate": 0.5,
        "answered_rate": 0.5,
        "refused_unanswerable_rate": 1.0,
        "uncited_rate": 1 / 3,
        "error_rate": 0.0,
        "unsupported_claims_mean": 0.0,
        "unsupported_numbers_mean": 0.0,
        "truncated_rate": 0.0,
        "prompt_cut_rate": 0.0,
    }
    assert row(["a.md"], "answered").to_dict()["cited_filenames"] == ["a.md"]


class AnsweringRepository(FakeRepository):
    """A FakeRepository that can also list a file's chunks (the answer contexts)."""

    def chunks_for_filename(self, settings: AppSettings, filename: str) -> list[dict[str, Any]]:
        return [
            dict(point.payload or {})
            for point in self._points
            if (point.payload or {}).get("filename") == filename
        ]


class ScriptedGenerator:
    """Rewrites a follow-up to a fixed query and answers with a fixed, cited text."""

    def __init__(self, answer: str) -> None:
        self.answer = answer
        self.prompts: list[list[Any]] = []

    def complete(self, messages: Sequence[Any], settings: AppSettings) -> str:
        self.prompts.append(list(messages))
        if "standalone" in messages[0]["content"].lower():
            return "standalone question about c2"
        return self.answer

    def stream(self, messages: Sequence[Any], settings: AppSettings) -> Any:
        yield self.complete(messages, settings)


def test_answer_mode_goes_through_the_api_answer_path_with_history() -> None:
    from eval.harness import RetrievalExample, answer_for_question

    points = [_point("c1", "a.md"), _point("c2", "b.md")]
    generator = ScriptedGenerator("It is sixty euros [1].")
    row = answer_for_question(
        RetrievalExample(
            question="And what about that one?",
            reference=None,
            relevant_filenames=frozenset({"b.md"}),
            relevant_chunk_ids=frozenset(),
            history=(
                {"role": "user", "content": "Tell me about c2"},
                {"role": "assistant", "content": "c2 is a chunk."},
            ),
            answer_contains=("60 euros", "sixty euros"),
        ),
        repository=AnsweringRepository(points),
        embedding_provider=FakeEmbeddingProvider(),
        reranker=FakeReranker(["c2", "c1"]),
        generator=generator,
        settings=make_settings(),
    )
    # The follow-up was condensed (two LLM calls) and answered with the conversation.
    assert len(generator.prompts) == 2
    answer_prompt = generator.prompts[-1]
    assert any(m["content"] == "Tell me about c2" for m in answer_prompt)
    assert row.answer_status == "answered"
    assert row.cited_filenames == ["b.md"]
    assert row.fact_hit is True
    # Contexts are the prompt's passages, top-ranked first, read back from the trace.
    assert row.contexts[0] == "c2"


def test_answer_rows_are_saved_as_they_finish_and_a_run_resumes(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    import json

    from eval.harness import RetrievalExample, partial_path, run_answer_eval

    class Broken(ScriptedGenerator):
        def complete(self, messages: Sequence[Any], settings: AppSettings) -> str:
            raise RuntimeError("provider timed out")

    def example(question: str) -> RetrievalExample:
        return RetrievalExample(
            question=question,
            reference=None,
            relevant_filenames=frozenset({"a.md"}),
            relevant_chunk_ids=frozenset(),
            answer_contains=("c1",),
        )

    class Collab:
        def __init__(self, generator: Any) -> None:
            self.repository = AnsweringRepository([_point("c1", "a.md")])
            self.embedding_provider = FakeEmbeddingProvider()
            self.reranker = FakeReranker(["c1"])
            self.generator = generator
            self.settings = make_settings()

    examples = [example("first"), example("second")]
    output = tmp_path / "answers.json"
    # A failing question is kept as an error row; the run goes on — and a run where
    # every question failed exits 1.
    assert run_answer_eval(examples, Collab(Broken("x")), output) == 1  # type: ignore[arg-type]
    rows = json.loads(output.read_text())["examples"]
    assert [r["answer_status"] for r in rows] == ["error", "error"]
    assert "error_rate: 1.000" in capsys.readouterr().out
    assert not partial_path(output).exists()

    # An interrupted run left one saved row: --resume answers only the other.
    # Its last line was cut off mid-write by the kill.
    partial_path(output).write_text(
        json.dumps({"index": 0, "row": {"question": "first", "answer": "kept c1 [1]"}})
        + '\n{"index": 1, "row": {"quest'
    )
    generator = ScriptedGenerator("c1 it is [1].")
    run_answer_eval(examples, Collab(generator), output, resume=True)  # type: ignore[arg-type]
    rows = json.loads(output.read_text())["examples"]
    assert [r["answer"] for r in rows] == ["kept c1 [1]", "c1 it is [1]."]
    # The kept row is scored against the dataset's facts as they are now.
    assert rows[0]["fact_hit"] is True
    assert len(generator.prompts) == 1
    assert "[2/2] answered" in capsys.readouterr().out

    # A row saved as failed is asked again on --resume, not kept as a failure.
    partial_path(output).write_text(
        json.dumps({"index": 0, "row": {"question": "first", "answer": "kept c1 [1]"}})
        + "\n"
        + json.dumps(
            {"index": 1, "row": {"question": "second", "answer": "", "error": "timed out"}}
        )
        + "\n"
    )
    generator = ScriptedGenerator("c1 again [1].")
    run_answer_eval(examples, Collab(generator), output, resume=True)  # type: ignore[arg-type]
    rows = json.loads(output.read_text())["examples"]
    assert [r["answer"] for r in rows] == ["kept c1 [1]", "c1 again [1]."]
    assert len(generator.prompts) == 1


def test_answer_contains_is_validated_and_scored(tmp_path: Path) -> None:
    from eval.harness import AnswerRow, RetrievalExample, answer_metrics, states_fact

    assert states_fact("It is Sixty  euros [1].", ["sixty euros"]) is True
    assert states_fact("It is seventy euros.", ["sixty euros", "60 euros"]) is False
    assert states_fact("anything", []) is None
    path = tmp_path / "d.jsonl"
    path.write_text(
        '{"question": "q", "expect_no_context": true, "answer_contains": ["x"]}\n',
        encoding="utf-8",
    )
    with pytest.raises(HarnessDataError, match="answer_contains"):
        load_retrieval_dataset(path)
    examples = [
        RetrievalExample("q", None, frozenset(), frozenset(), answer_contains=("x",)),
        RetrievalExample("q", None, frozenset(), frozenset(), answer_contains=("y",)),
    ]
    rows = [
        AnswerRow("q", "x", ["c"], None, fact_hit=True),
        AnswerRow("q", "z", ["c"], None, fact_hit=False),
    ]
    assert answer_metrics(examples, rows)["fact_hit_rate"] == 0.5
    assert AnswerRow.from_dict(rows[0].to_dict()) == AnswerRow("q", "x", ["c"], None, fact_hit=True)


def test_answer_rows_feed_ragas_with_the_unscorable_ones_left_out(tmp_path: Path) -> None:
    from eval.harness import AnswerRow
    from eval.ragas_runner import load_examples

    rows = [
        AnswerRow("ok", "It is c1 [1].", ["c1 text"], "c1"),
        AnswerRow("failed", "", [""], None, answer_status="error", error="Timeout"),
        AnswerRow("refused", "Not covered.", [""], None, answer_status="no_context"),
    ]
    path = tmp_path / "answers.json"
    import json

    path.write_text(json.dumps([row.to_dict() for row in rows]))
    assert [example.question for example in load_examples(path)] == ["ok"]


def test_the_baseline_gate_covers_every_level_it_measured(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    import json

    from eval.harness import _check_baseline

    results = {
        "aggregate": {
            "filename": {"hit@1": 1.0},
            "unanswerable": {"no_context_rate": 0.5},
        },
        "fingerprint": {},
    }
    baseline = {
        "aggregate": {
            "filename": {"hit@1": 1.0},
            "unanswerable": {"no_context_rate": 1.0},
        },
        "fingerprint": {},
    }
    path = tmp_path / "baseline.json"
    path.write_text(json.dumps(baseline))
    assert _check_baseline(results, path, 0.05) == 1
    assert "unanswerable: no_context_rate" in capsys.readouterr().err


def test_the_answer_run_reads_each_document_once() -> None:
    from eval.harness import RetrievalExample, answer_for_question

    class Counting(AnsweringRepository):
        reads = 0

        def chunks_for_filename(self, settings: AppSettings, filename: str) -> Any:
            type(self).reads += 1
            return super().chunks_for_filename(settings, filename)

    repository = Counting([_point("c1", "a.md")])
    texts: dict[str, dict[str, str]] = {}
    for question in ("first", "second"):
        row = answer_for_question(
            RetrievalExample(question, None, frozenset({"a.md"}), frozenset()),
            repository=repository,
            embedding_provider=FakeEmbeddingProvider(),
            reranker=FakeReranker(["c1"]),
            generator=ScriptedGenerator("c1 [1]."),
            settings=make_settings(),
            texts=texts,
        )
        assert row.contexts == ["c1"]
    # The prompt's own Context block is read now; a document at most once.
    assert Counting.reads <= 1


@pytest.mark.parametrize(
    ("name", "content", "message"),
    [
        ("d.csv", "question\n", "must be a .json or .jsonl file"),
        ("d.jsonl", '{"question": "q"}\n{oops\n', "Invalid JSON on line 2"),
        ("d.json", "{oops", "not valid JSON"),
        ("d.json", '{"rows": []}', "must be a list or contain an 'examples' list"),
        ("d.json", '["just a string"]', "must be a JSON object"),
        ("d.json", "[]", "at least one example"),
        ("d.jsonl", '{"question": "q", "reference": 3}\n', "'reference' must be a string"),
        ("d.jsonl", '{"question": "q", "expect_no_context": "yes"}\n', "must be true or false"),
        (
            "d.jsonl",
            '{"question": "q", "expect_no_context": true, "relevant_filenames": ["a.md"]}\n',
            "can't also name relevant",
        ),
        ("d.jsonl", '{"question": "q", "history": [{"role": "bot", "content": "x"}]}\n', "history"),
        ("d.jsonl", '{"question": "  "}\n', "'question' must be a non-empty string"),
    ],
)
def test_a_malformed_dataset_is_refused_with_its_reason(
    tmp_path: Path, name: str, content: str, message: str
) -> None:
    path = tmp_path / name
    path.write_text(content, encoding="utf-8")
    with pytest.raises(HarnessDataError, match=message):
        load_retrieval_dataset(path)


def test_main_runs_retrieval_and_answer_modes_with_their_options(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    import eval.harness as harness

    dataset = tmp_path / "d.jsonl"
    dataset.write_text(
        '{"question": "a?", "relevant_filenames": ["a.md"]}\n'
        '{"question": "b?", "relevant_filenames": ["b.md"]}\n',
        encoding="utf-8",
    )
    calls: list[tuple[str, Any]] = []
    monkeypatch.setattr(harness, "get_settings", lambda: make_settings())
    monkeypatch.setattr(harness, "Collaborators", lambda settings: "collaborators")

    def fake_retrieval(examples: Any, collab: Any, ks: Any, arm: str) -> dict[str, Any]:
        calls.append(("retrieval", (len(examples), ks, arm)))
        return {"aggregate": {}, "fingerprint": {}}

    def fake_baseline(results: Any, path: Path, max_regression: float) -> int:
        calls.append(("baseline", (path.name, max_regression)))
        return 1

    def fake_answer(
        examples: Any, collab: Any, output: Path, *, resume: bool, replay: Any = None
    ) -> int:
        calls.append(("answer", (len(examples), output.name, resume)))
        return 0

    monkeypatch.setattr(harness, "run_retrieval_eval", fake_retrieval)
    monkeypatch.setattr(harness, "_check_baseline", fake_baseline)
    monkeypatch.setattr(harness, "run_answer_eval", fake_answer)

    out = tmp_path / "r.json"
    assert harness.main(["retrieval", str(dataset), "--arm", "fused", "--output", str(out)]) == 0
    assert calls[-1] == ("retrieval", (2, harness.DEFAULT_KS, "fused"))
    assert out.exists()
    baseline = tmp_path / "b.json"
    assert (
        harness.main(
            ["retrieval", str(dataset), "--baseline", str(baseline), "--max-regression", "0.1"]
        )
        == 1
    )
    assert calls[-1] == ("baseline", ("b.json", 0.1))
    answers = tmp_path / "a.json"
    assert (
        harness.main(["answer", str(dataset), "--output", str(answers), "--limit", "1", "--resume"])
        == 0
    )
    assert calls[-1] == ("answer", (1, "a.json", True))
    bad = tmp_path / "bad.jsonl"
    bad.write_text("{oops\n", encoding="utf-8")
    assert harness.main(["retrieval", str(bad)]) == 2
    assert "Invalid JSON" in capsys.readouterr().err


def test_a_corpus_can_say_when_its_documents_were_uploaded(tmp_path: Path) -> None:
    from eval.harness import UPLOAD_TIMES_FILE, ingestible_files, upload_times

    (tmp_path / "a.md").write_text("# A")
    (tmp_path / UPLOAD_TIMES_FILE).write_text('{"a.md": "2021-03-01"}')

    assert upload_times(tmp_path) == {"a.md": 1614556800.0}
    # The manifest is a dotfile: never ingested itself.
    files, _ = ingestible_files(tmp_path)
    assert [path.name for path in files] == ["a.md"]
    assert upload_times(tmp_path / "missing") == {}
