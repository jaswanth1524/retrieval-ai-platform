"""Pass 41: the pass 40 leftovers and the RAGAS runner with a local judge."""

from __future__ import annotations

import hashlib
import os
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

from tests.factories import make_test_settings


def test_a_url_refresh_re_indexes_a_page_the_word_heuristic_sized() -> None:
    # The listing calls such a page stale once the tokenizer works (is_stale), but the
    # refresh compared only the chunker version and fingerprints, called it unchanged,
    # and it was never re-indexed.
    from api.documents import CHUNKER_VERSION
    from api.repository import DocumentMetadata
    from api.url_fetch import FetchedDocument
    from api.url_refresh import _same_as_indexed

    content = b"same page"
    meta = DocumentMetadata(
        1,
        1,
        len(content),
        None,
        chunker_version=CHUNKER_VERSION,
        content_sha256=hashlib.sha256(content).hexdigest(),
        chunking_fingerprints=frozenset({"fp"}),
        heuristic_chunked=True,
    )
    fetched = FetchedDocument("a.html", content, "https://example.com/a")
    assert not _same_as_indexed(fetched, meta, "fp")
    # Still the heuristic now (no tokenizer): re-indexing would change nothing.
    assert _same_as_indexed(fetched, meta, "fp", "heuristic")


def test_the_ingest_service_says_how_it_sizes_chunks() -> None:
    from api.chunking import HeuristicTokenCounter
    from api.ingest_service import IngestService

    def service(counter: object) -> IngestService:
        return IngestService(None, None, make_test_settings(), counter)  # type: ignore[arg-type]

    assert service(HeuristicTokenCounter()).counter_mode == "heuristic"
    # Not loaded yet (no mode, or "unknown"): judged as if the tokenizer will load.
    assert service(SimpleNamespace(mode="unknown")).counter_mode == "hf"
    assert service(SimpleNamespace()).counter_mode == "hf"


def _index(count: int) -> bytes:
    return (
        b'<sitemapindex xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">'
        + b"".join(
            f"<sitemap><loc>https://site.example/p{i}.xml</loc></sitemap>".encode()
            for i in range(count)
        )
        + b"</sitemapindex>"
    )


def test_child_sitemaps_not_read_are_reported_not_only_logged() -> None:
    from api.sitemap import read_sitemap
    from api.url_fetch import FetchedDocument, UrlFetchError

    def fetch(url: str) -> FetchedDocument:
        if url.endswith("sitemap.xml"):
            return FetchedDocument("s.xml", _index(5), url)
        if url.endswith("p1.xml"):
            raise UrlFetchError("The site answered 500.")
        time.sleep(0.05)
        page = f"<url><loc>{url[:-4]}.html</loc></url>".encode()
        return FetchedDocument(
            "s.xml",
            b'<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">' + page + b"</urlset>",
            url,
        )

    found = read_sitemap(
        "https://site.example/sitemap.xml", fetch, same_host=True, limit=100, budget_seconds=0.12
    )
    whys = dict(found.problems)
    assert whys["https://site.example/p1.xml"] == "this sitemap could not be read"
    assert "not read: out of time" in whys["https://site.example/sitemap.xml"]


def test_a_sitemap_import_status_lists_what_reading_the_listing_left_out() -> None:
    from api import sitemap

    job = SimpleNamespace(
        queue=SimpleNamespace(ingest_service=SimpleNamespace(settings=make_test_settings()))
    )
    original = sitemap._executor

    class Refusing:
        def submit(self, *_: object) -> None:
            raise RuntimeError("shutting down")

    sitemap._executor = lambda: Refusing()  # type: ignore[assignment,return-value]
    try:
        status = sitemap.start_page_import(
            [],
            job,  # type: ignore[arg-type]
            "https://site.example/sitemap.xml",
            problems=[
                ("https://site.example/p1.xml?token=secret", "this sitemap could not be read")
            ],
        )
    finally:
        sitemap._executor = original
    assert status.problems == ["https://site.example/p1.xml: this sitemap could not be read"]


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


_REFUSAL = (
    "The provided documents do not contain enough information to determine who won the "
    "1998 FIFA World Cup."
)


@pytest.mark.parametrize(
    "explanation",
    [
        # qwen2.5, live: labelled "answered", so the badge said nothing and the refusal
        # went back as history.
        "[1] and [2] are related to company policies and travel procedures, while [3] is "
        "an Excel document about procurement policies, none of which mention the 1998 "
        "FIFA World Cup winner.",
        "The sources [1][2] are only about company policies.",
        "They discuss travel and leave [1][2].",
        "Both focus on company policies [1][2].",
        "[1] covers travel and [2] covers leave, neither of which mentions sports.",
    ],
)
def test_a_refusal_that_says_what_its_sources_are_about_is_not_an_answer(
    explanation: str,
) -> None:
    from api.citations import answer_status

    assert answer_status(f"{_REFUSAL} {explanation}", 2, 3) == "insufficient_context"


@pytest.mark.parametrize(
    "answer",
    [
        "The documents do not say who books trains. They cover economy flights only [1].",
        "The documents do not name the approver. The documents related to travel set a "
        "meal allowance of sixty euros [1].",
        "The documents do not list costs. There are three options, none of which require "
        "approval [1].",
        "Three vendors are listed, none of which require a sanctions waiver [1].",
    ],
)
def test_answers_that_read_like_those_refusals_stay_answers(answer: str) -> None:
    from api.citations import answer_status

    assert answer_status(answer, 1, 3) == "answered"


def _passage(text: str) -> object:
    from api.reranking import RerankedChunk

    return RerankedChunk(
        point_id="p1",
        filename="remote_work_policy.md",
        page=1,
        section="Schedule",
        chunk_id="c1",
        text=text,
        retrieval_score=0.5,
        rerank_score=0.5,
    )


def test_a_year_the_question_names_is_not_an_unsupported_number() -> None:
    # Live (recency set, qwen2.5): a right answer was flagged "states a number that the
    # passages it cites don't contain" for the year, which is only the upload date.
    from api.citations import unsupported_numbers

    chunks = [_passage("Employees may work remotely up to two days a week.")]
    answer = "Under the 2021 remote work policy, employees may work remotely two days a week [1]."
    assert unsupported_numbers(answer, chunks) == 1  # type: ignore[arg-type]
    question = "Under the 2021 remote work policy, how many days a week could employees work?"
    assert unsupported_numbers(answer, chunks, question) == 0  # type: ignore[arg-type]
    # Only years: a figure the question proposes is still checked.
    wrong = "Employees may work remotely three days a week [1]."
    assert unsupported_numbers(wrong, chunks, "Is it three days a week?") == 1  # type: ignore[arg-type]
