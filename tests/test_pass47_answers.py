"""Pass 47: answers, streaming, Continue and ``/v1`` (each fails on the code before)."""

from __future__ import annotations

import json
from collections.abc import Iterator, Sequence
from datetime import datetime
from typing import Any

import pytest
from fastapi.testclient import TestClient
from qdrant_client import QdrantClient

from api.dependencies import clear_dependency_caches, get_generator
from api.generation import GenerationError
from api.ingest_service import IngestService
from api.llm import note_fallback, reset_finish_reason
from api.openai_format import ChatChunks, answer_alone
from api.provider_health import check_ollama_reachable
from api.repository import VectorRepository
from tests.routes_http.support import hermetic_app, upload_and_wait
from tests.test_pass17_answers import _sse_events
from tests.test_pass21_features import _DOC, route_settings
from tests.test_pass26_answers import _docx_dated
from tests.test_pass42_fixes import DECLINE, _Generator, _pipeline
from tests.test_pipeline import (
    StaticEmbeddingProvider,
    WordTokenCounter,
    expand_with_neighbors,
    make_embedding,
    make_settings,
    search_and_rerank,
)

# ---- C1: /v1 streaming -----------------------------------------------------------------------


@pytest.mark.parametrize(
    "streamed",
    [
        "[1] filename=leave.md; page=1; section=Leave\nStaff get 28 days [1].",
        "Staff get 28 days [1, section=Leave].",
        "Staff get 28 days [ [1] filename=leave.md; page=1; section=Leave ].",
    ],
)
def test_a_repeated_source_line_does_not_send_the_answer_twice(streamed: str) -> None:
    chunks = ChatChunks(include_usage=False)
    chunks({"type": "delta", "text": streamed})
    frames = chunks({"type": "done", "answer": "Staff get 28 days [1].", "sources": []})

    sent = [json.loads(frame[6:]) for frame in frames.split("\n\n")[:-2]]
    assert "".join(c["choices"][0]["delta"].get("content", "") for c in sent) == ""
    assert "filename=" not in answer_alone(streamed) and "section=" not in answer_alone(streamed)


# ---- C2, C3, C6: Continue --------------------------------------------------------------------


class _Cut:
    """An answer cut off at the token limit, then further replies, each with how it ended."""

    def __init__(self, first: str, *later: str | tuple[str, str]) -> None:
        replies = [said if isinstance(said, tuple) else (said, "stop") for said in later]
        self.says = [(first, "length"), *replies]
        self.calls = 0

    def complete(self, messages: Any, settings: Any) -> str:
        return "".join(self.stream(messages, settings))

    def stream(self, messages: Any, settings: Any) -> Iterator[str]:
        text, end = self.says[self.calls]
        self.calls += 1
        if self.calls > 1:
            note_fallback("the-other-model")
        yield text
        reset_finish_reason(end)


def _continued(generator: _Cut, document: bytes = _DOC, **asked: Any) -> dict[str, Any]:
    settings = asked.pop("settings", {})
    clear_dependency_caches()
    app = hermetic_app(
        route_settings(followups_enabled=False, **settings), QdrantClient(":memory:")
    )
    app.dependency_overrides[get_generator] = lambda: generator
    try:
        with TestClient(app) as client:
            upload_and_wait(client, "leave.md", document)
            first = client.post(
                "/questions", json={"question": "How much annual leave?", **asked}
            ).json()
            reply = client.post("/questions/continue", json={"trace_id": first["trace_id"]})
            done = next(e for e in _sse_events(reply.text) if e["type"] == "done")
            done["trace"] = client.get(f"/traces/{done['trace_id']}").json()
            return done
    finally:
        clear_dependency_caches()


@pytest.mark.parametrize(("continued", "retried"), [("stop", "length"), ("length", "stop")])
def test_a_continued_answer_ends_as_the_reply_that_was_kept(continued: str, retried: str) -> None:
    """The one kept is the citation retry's, which has a finish of its own: cut off, it
    was reported whole and Continue went away."""

    generator = _Cut(
        "Purple elephants dance",
        "Nothing cited here either.",  # the first answer's own retry, not kept
        (" across violet meadows.", continued),
        ("Staff get 28 [1]", retried),
    )
    done = _continued(generator, settings={"citation_retry_mode": "llm"})

    assert generator.calls == 4 and done["answer"].startswith("Staff get 28 [1]")
    assert done["truncated"] is done["trace"]["truncated"] is (retried == "length")


def test_a_continued_answers_trace_names_the_model_that_wrote_it() -> None:
    done = _continued(_Cut("Staff take annual leave of", " 28 days [1]."))
    assert done["trace"]["fallback_model"] == "the-other-model"


def test_a_continued_answer_is_held_to_the_pages_it_was_asked_about() -> None:
    document = b"# Leave\nStaff take 28 days of annual leave.\n\n# Trips\nA meal costs 45 euros."
    done = _continued(
        _Cut("Staff take 28 days [1].", " A day of annual leave costs 45 euros [1]."),
        document,
        section="Leave",
        settings={"answer_self_check": True, "min_section_words": 0, "context_neighbor_radius": 1},
    )
    (check,) = [c for c in done["verification"] if "45" in c["sentence"]]
    assert check["missing_numbers"] == ["45"]


# ---- C4: a second hop that fails --------------------------------------------------------------


def test_a_second_hop_that_fails_keeps_the_first_answer() -> None:
    class Fails(_Generator):
        def complete(self, messages: Any, settings: Any) -> str:
            if self.calls:
                raise GenerationError("the model went away")
            return super().complete(messages, settings)

    pipeline = _pipeline(Fails([DECLINE]), insufficient_context_second_hop=True)
    grounded = pipeline.answer("Who manages the person who approves the budget form?")
    assert grounded.answer == DECLINE and grounded.sources == []


# ---- C5: clipped neighbours -------------------------------------------------------------------


def test_clipping_a_neighbour_never_cuts_the_passage_itself() -> None:
    settings = make_settings(
        context_neighbor_radius=1,
        chunk_size_tokens=12,
        chunk_overlap_tokens=6,
        context_neighbor_max_chars=9,
    )
    repository = VectorRepository(QdrantClient(":memory:"))
    IngestService(
        repository,
        StaticEmbeddingProvider([make_embedding(1.0) for _ in range(4)]),
        settings,
        token_counter=WordTokenCounter(),
    ).ingest(
        "guide.md",
        b"# N\nOne two three four. Five sixteen seventeen eight. Nine ten eleven twelve. "
        b"Then come the last ones. And more words follow.",
    )
    chunks = {c.chunk_ordinal: c for c in search_and_rerank(repository, settings, "one")}
    assert chunks[2].text.endswith("Nine ten eleven twelve.")
    assert chunks[3].text == "Nine ten eleven twelve. Then come the last ones."

    (wide,) = expand_with_neighbors([chunks[3]], repository, settings)

    assert (
        wide.expanded_text
        == "eight.\n\nNine ten eleven twelve. Then come the last ones.\n\nAnd more"
    )


# ---- C6: the small ones -----------------------------------------------------------------------


def test_a_malformed_ollama_address_is_not_an_error() -> None:
    settings = make_settings(ollama_base_url="http://localhost:port")
    assert check_ollama_reachable(settings) is False


def test_a_search_kept_as_asked_is_not_reported_as_rewritten(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from api.pipeline_core import PipelineCore

    clear_dependency_caches()
    monkeypatch.setattr(PipelineCore, "retrieval_query", lambda self, query, *_: query.strip())
    app = hermetic_app(route_settings(), QdrantClient(":memory:"))
    with TestClient(app) as client:
        upload_and_wait(client, "leave.txt", _DOC)
        history = [{"role": "user", "content": "Leave?"}, {"role": "assistant", "content": "Yes."}]
        found = client.post("/search", json={"query": " How much leave? ", "history": history})
    clear_dependency_caches()
    assert found.json()["searched_as"] is None


def test_a_picked_passage_keeps_its_date_in_the_prompt() -> None:
    prompts: list[Sequence[Any]] = []

    class Reads(_Cut):
        def stream(self, messages: Any, settings: Any) -> Iterator[str]:
            prompts.append(messages)
            yield "Staff take 28 days [1]."

    clear_dependency_caches()
    app = hermetic_app(
        route_settings(source_dates_in_prompt=True, followups_enabled=False),
        QdrantClient(":memory:"),
    )
    app.dependency_overrides[get_generator] = lambda: Reads("", "")
    with TestClient(app) as client:
        when = datetime(2026, 3, 1)
        upload_and_wait(client, "leave.docx", _docx_dated(when, when, "28 days of leave."))
        hit = client.post("/search", json={"query": "leave"}).json()["results"][0]
        client.post(
            "/questions",
            json={"question": "How much leave?", "chunk_ids": [hit["chunk_id"]]},
        )
    clear_dependency_caches()
    assert "date=2026-03" in str(prompts[-1])
