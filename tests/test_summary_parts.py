"""Summaries read part by part: parts that fail or are cut, page ranges and a focus."""

from __future__ import annotations

from collections.abc import Iterator, Sequence
from types import SimpleNamespace
from typing import Any

import pytest
from fastapi.testclient import TestClient
from qdrant_client import QdrantClient

from api.answer_cache import AnswerCache
from api.dependencies import clear_dependency_caches
from api.llm import ChatMessage, GenerationError
from api.settings import AppSettings
from api.summarize import NOTHING_RELEVANT, SummaryRequest
from tests.factories import make_test_settings
from tests.routes_http.support import hermetic_app, make_settings, upload_and_wait
from tests.test_summarize import (
    FakeRepository,
    NotesRecorder,
    ScriptedGenerator,
    _payload,
    _summarizer,
)
from tests.test_summarize import _long_document as _summarized_document
from tests.test_summarize import _settings as make_summary_settings


class _FlakyNotes(ScriptedGenerator):
    """Notes calls: the first ``fail`` fail (part 1 twice: skipped), then succeed."""

    def __init__(self, fail: int, **kwargs: Any) -> None:
        super().__init__(**kwargs)
        self.fail = fail

    def _reply(self, messages: Sequence[ChatMessage], settings: AppSettings) -> str:
        if "Excerpts from" in messages[-1]["content"] and self.fail > 0:
            self.fail -= 1
            raise GenerationError("provider hiccup")
        return super()._reply(messages, settings)


def _long_document() -> FakeRepository:
    text = "word " * 150
    return FakeRepository({"a.txt": [_payload("a.txt", n, text) for n in range(1, 9)]})


def test_a_part_that_fails_twice_is_left_out_and_reported() -> None:
    generator = _FlakyNotes(2, notes=["Part two [1].", "Part three [1].", "Part four [1]."])
    settings = make_test_settings(
        llm_provider="ollama", summary_batch_chars=1000, summary_max_batches=4
    )
    cache = AnswerCache(10, 3600)

    result = _summarizer(_long_document(), generator, settings, answer_cache=cache).summarize(
        SummaryRequest(mode="summarize", filenames=("a.txt",))
    )

    assert result.parts_skipped == 1
    assert result.grounded.answer
    assert len(cache._entries) == 0  # noqa: SLF001 - a partial summary isn't kept


def test_a_part_that_fails_once_is_tried_again() -> None:
    generator = _FlakyNotes(1)
    settings = make_test_settings(
        llm_provider="ollama", summary_batch_chars=1000, summary_max_batches=4
    )

    result = _summarizer(_long_document(), generator, settings).summarize(
        SummaryRequest(mode="summarize", filenames=("a.txt",))
    )

    assert result.parts_skipped == 0


def test_every_part_failing_is_still_an_error() -> None:
    generator = _FlakyNotes(1000)
    settings = make_test_settings(
        llm_provider="ollama", summary_batch_chars=1000, summary_max_batches=4
    )

    with pytest.raises(GenerationError):
        _summarizer(_long_document(), generator, settings).summarize(
            SummaryRequest(mode="summarize", filenames=("a.txt",))
        )


def test_notes_cut_off_at_the_limit_are_counted(monkeypatch: pytest.MonkeyPatch) -> None:
    import api.summarize as summarize_module

    monkeypatch.setattr(summarize_module, "stopped_at_token_limit", lambda: True)
    settings = make_test_settings(
        llm_provider="ollama", summary_batch_chars=1000, summary_max_batches=4
    )

    result = _summarizer(_long_document(), ScriptedGenerator(), settings).summarize(
        SummaryRequest(mode="summarize", filenames=("a.txt",))
    )

    assert result.notes_truncated >= 2


def test_the_cli_says_when_summary_parts_were_left_out_or_cut_off() -> None:
    import io

    from cli.__main__ import _print_sources
    from cli.client import StreamResult

    out = io.StringIO()
    done = {"sources": [], "parts_skipped": 1, "notes_truncated": 2}
    _print_sources(StreamResult(done=done, followups=[]), out)

    assert "1 part(s) left out" in out.getvalue()
    assert "notes on 2 part(s) stopped" in out.getvalue()


def test_a_summary_reads_only_its_page_range_and_is_cached_apart() -> None:
    from api.repository import PassageFilter

    repository = FakeRepository(
        {"a.txt": [_payload("a.txt", n, f"Page {n} text.", page=n) for n in range(1, 7)]}
    )
    generator = ScriptedGenerator(answer="Pages two to three [1].")
    cache = AnswerCache(10, 3600)
    summarizer = _summarizer(repository, generator, answer_cache=cache)
    narrowed = SummaryRequest(
        mode="summarize", filenames=("a.txt",), narrow=PassageFilter(page_min=2, page_max=3)
    )

    result = summarizer.summarize(narrowed)

    prompt = generator.calls[-1][-1]["content"]
    assert "Page 2 text." in prompt and "Page 3 text." in prompt
    assert "Page 1 text." not in prompt and "Page 4 text." not in prompt
    assert result.chunks_total == 2
    from api.summarize import task_description

    assert task_description(narrowed).endswith("Only pages 2-3.")
    whole = summarizer.summarize(SummaryRequest(mode="summarize", filenames=("a.txt",)))
    assert whole.grounded.cached is False and whole.chunks_total == 6


def test_a_page_range_is_for_a_summary_of_one_document() -> None:
    from pydantic import ValidationError

    from api.schemas import SummaryRequest as SummaryBody

    SummaryBody(mode="summarize", filenames=["a.txt"], page_min=2)
    with pytest.raises(ValidationError, match="narrows a summary of one document"):
        SummaryBody(mode="compare", filenames=["a.txt", "b.txt"], page_min=2)


@pytest.fixture
def client() -> Iterator[TestClient]:
    clear_dependency_caches()
    with TestClient(hermetic_app(make_settings(), QdrantClient(":memory:"))) as client:
        yield client
    clear_dependency_caches()


def test_a_summary_of_pages_with_nothing_on_them_is_refused(client: TestClient) -> None:
    assert upload_and_wait(client, "a.txt", b"Intro\nalpha beta gamma")["state"] == "done"

    empty = client.post(
        "/questions/summary", json={"mode": "summarize", "filenames": ["a.txt"], "page_min": 5}
    )
    assert empty.status_code == 400
    assert "no passages from page 5 on" in empty.json()["detail"]
    missing = client.post(
        "/questions/summary", json={"mode": "summarize", "filenames": ["b.txt"], "page_min": 5}
    )
    assert missing.status_code == 404


def test_the_summary_cap_counts_the_page_range() -> None:
    from api.repository import PassageFilter
    from api.summarize import SUMMARY_MAX_DOCUMENT_CHUNKS, SummaryRequest, SummaryTooLargeError
    from tests.test_summarize import FakeRepository, ScriptedGenerator, _payload, _summarizer

    pages = [_payload("a.txt", n, f"Page {n} text.", page=n) for n in range(1, 7)]
    # Far too long to summarize whole; pages 2-3 are two passages.
    repository = FakeRepository({"a.txt": pages})
    repository.counts["a.txt"] = SUMMARY_MAX_DOCUMENT_CHUNKS + 1
    summarizer = _summarizer(repository, ScriptedGenerator(answer="Pages two and three [1]."))

    with pytest.raises(SummaryTooLargeError):
        summarizer.check_documents(["a.txt"])
    narrow = PassageFilter(page_min=2, page_max=3)
    summarizer.check_documents(["a.txt"], narrow)
    result = summarizer.summarize(SummaryRequest("summarize", ("a.txt",), narrow=narrow))
    assert result.chunks_total == 2


def test_a_summary_part_is_retried_only_when_another_try_could_help() -> None:

    from api.llm import GenerationError
    from api.summarize import SummaryRequest
    from tests.factories import make_test_settings
    from tests.test_summarize import FakeRepository, ScriptedGenerator, _payload, _summarizer

    class Failing(ScriptedGenerator):
        def __init__(self, error: GenerationError) -> None:
            super().__init__(answer="Summary [1].")
            self.error = error
            self.note_calls = 0

        def _reply(self, messages: Sequence[ChatMessage], settings: AppSettings) -> str:
            if "Excerpts from" in messages[-1]["content"] and self.note_calls == 0:
                self.note_calls += 1
                raise self.error
            return super()._reply(messages, settings)

    text = "word " * 150
    repository = FakeRepository({"a.txt": [_payload("a.txt", n, text) for n in range(1, 9)]})
    settings = make_test_settings(
        llm_provider="ollama", summary_batch_chars=1000, summary_max_batches=4
    )
    request = SummaryRequest(mode="summarize", filenames=("a.txt",))

    hiccup = _summarizer(repository, Failing(GenerationError("hiccup")), settings)
    assert hiccup.summarize(request, use_cache=False).parts_skipped == 0
    timed_out = Failing(GenerationError("timed out", worth_retrying=False))
    result = _summarizer(repository, timed_out, settings).summarize(request, use_cache=False)
    assert result.parts_skipped == 1


def test_a_summary_whose_prompt_was_cut_says_so_and_is_not_cached() -> None:
    import api.llm as llm
    from api.answer_cache import AnswerCache
    from api.summarize import SummaryRequest
    from tests.test_summarize import FakeRepository, ScriptedGenerator, _payload, _summarizer

    class _CutPrompt(ScriptedGenerator):
        def complete(self, messages: Sequence[ChatMessage], settings: AppSettings) -> str:
            reply = super().complete(messages, settings)
            llm.carry_prompt_cut(True)  # what the usage of a cut prompt notes
            return reply

    repository = FakeRepository({"a.txt": [_payload("a.txt", 1, "Alpha is first.")]})
    generator = _CutPrompt(answer="Alpha comes first [1].")
    summarizer = _summarizer(
        repository, generator, answer_cache=AnswerCache(max_entries=8, ttl_seconds=60)
    )
    request = SummaryRequest(mode="summarize", filenames=("a.txt",))

    first = summarizer.summarize(request)
    again = summarizer.summarize(request)

    assert first.grounded.prompt_cut and again.grounded.prompt_cut
    assert not again.grounded.cached and len(generator.calls) == 2


def test_a_summary_reads_its_passages_without_counting_them_again() -> None:
    from api.summarize import DocumentSummarizer

    counted: list[str] = []
    repository = SimpleNamespace(
        chunks_for_filename=lambda settings, filename, narrow=None, *, limit=None: [
            {"text": "Alpha.", "filename": "a.md", "chunk_id": "c1", "page": 1}
        ],
        chunk_count_for_filename=lambda *a, **k: counted.append("count") or 1,
    )
    holder = SimpleNamespace(_repository=repository, _checked_count=lambda *a: counted.append("x"))
    chunks = DocumentSummarizer._document_chunks(holder, make_test_settings(), "a.md")  # type: ignore[arg-type]
    assert len(chunks) == 1 and counted == []


def test_a_focus_is_asked_about_by_name_in_every_part() -> None:
    # "Bears on the task" with an offer to reply NOTHING RELEVANT: llama3.1:8b took it for
    # a lease's deposit, which the lease states, and the summary was a refusal.
    settings = make_summary_settings(llm_provider="ollama", summary_batch_chars=3000)
    generator = NotesRecorder()
    request = SummaryRequest(
        mode="summarize", filenames=("long.txt",), instruction="the deposit\nand the rent"
    )
    list(_summarizer(_summarized_document(3), generator, settings).summarize_stream(request))
    assert len(generator.notes_prompts) > 1
    for prompt in generator.notes_prompts:
        assert "what these excerpts say about: the deposit and the rent\n" in prompt
        assert f"Only if no excerpt mentions it at all, reply exactly: {NOTHING_RELEVANT}" in prompt
