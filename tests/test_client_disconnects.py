"""A reader who leaves stops the work done for them, and a stream always ends."""

from __future__ import annotations

import threading
from collections.abc import Sequence
from types import SimpleNamespace
from typing import Any

import pytest

from api.generation import ChatMessage
from api.llm import reset_finish_reason
from api.settings import AppSettings
from tests.helpers.answers import one_document_pipeline
from tests.test_pipeline import FakeGenerator, make_settings


def test_a_sync_answer_stops_before_generation_when_the_client_has_gone() -> None:
    from api.pipeline import QuestionAbandoned

    calls: list[str] = []

    class _Counting(FakeGenerator):
        def complete(self, messages: Sequence[ChatMessage], settings: AppSettings) -> str:
            calls.append("complete")
            return super().complete(messages, settings)

    pipeline = one_document_pipeline(_Counting("Alpha is documented [1]."))
    import pytest

    with pytest.raises(QuestionAbandoned):
        pipeline.answer("alpha", should_stop=lambda: True)
    assert calls == []
    assert pipeline.answer("alpha").answer == "Alpha is documented [1]."


def test_a_sync_summary_stops_between_parts_when_its_client_has_gone() -> None:
    import threading

    import pytest

    from api.pipeline import QuestionAbandoned
    from api.summarize import SummaryRequest
    from tests.test_summarize import (
        FakeRepository,
        ScriptedGenerator,
        _payload,
        _settings,
        _summarizer,
    )

    left = threading.Event()

    class _LeavesAfterOne(ScriptedGenerator):
        def complete(self, messages: Sequence[ChatMessage], settings: AppSettings) -> str:
            left.set()
            return super().complete(messages, settings)

    texts = ["word " * 150 for _ in range(4)]
    repository = FakeRepository(
        {"a.txt": [_payload("a.txt", index, text) for index, text in enumerate(texts, 1)]}
    )
    generator = _LeavesAfterOne(notes=["n [1]."] * 4)
    summarizer = _summarizer(repository, generator, _settings(summary_batch_chars=1000))

    with pytest.raises(QuestionAbandoned):
        summarizer.summarize(
            SummaryRequest(mode="summarize", filenames=("a.txt",)), should_stop=left.is_set
        )
    assert len(generator.calls) == 1


def test_a_client_leaving_while_a_continue_waits_for_the_model_ends_quietly(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import api.answer_stream as answer_stream
    from api.continuation import ContinuePlan
    from api.run_coordination import QuestionAbandoned

    def _abandoned(settings: AppSettings, should_stop: Any) -> Any:
        yield {"type": "stage", "stage": "waiting_for_model"}
        raise QuestionAbandoned

    monkeypatch.setattr(answer_stream, "wait_for_model", _abandoned)
    trace = SimpleNamespace(
        answer="Alpha is",
        prompt_messages=[{"role": "user", "content": "q"}],
        config=None,
        candidates=[],
        citation_backfilled=False,
    )
    pipeline = SimpleNamespace(_remember_prompt_passages=lambda chunks: None)
    events = list(
        answer_stream.StreamingAnswers.continue_stream(
            pipeline,  # type: ignore[arg-type]
            ContinuePlan(trace, []),  # type: ignore[arg-type]
            make_settings(),
        )
    )
    assert [e["type"] for e in events] == ["sources", "stage"]


def test_an_in_words_auto_continue_stops_reading_when_the_reader_leaves() -> None:
    from api.answer_stream import StreamingAnswers
    from tests.factories import make_test_settings

    pulled: list[str] = []
    closed: list[bool] = []

    class _Endless:
        def stream(self, messages: Any, settings: Any) -> Any:
            try:
                while True:
                    pulled.append("x")
                    yield " more"
            finally:
                closed.append(True)

    gone = {"now": False}

    def should_stop() -> bool:
        if pulled:
            gone["now"] = True
        return gone["now"]

    settings = make_test_settings(llm_provider="openai", openai_api_key="x", auto_continue_max=1)
    run = SimpleNamespace(parts=["Staff take annual leave"])
    reset_finish_reason("length")
    events = list(
        StreamingAnswers._auto_continue(
            None,  # type: ignore[arg-type]
            run,  # type: ignore[arg-type]
            settings,
            _Endless(),  # type: ignore[arg-type]
            [{"role": "user", "content": "leave?"}],
            should_stop,
        )
    )
    from api.llm import stopped_at_token_limit

    # Still cut off: the trace and done frame say so (not a finished answer).
    assert stopped_at_token_limit()
    reset_finish_reason()
    assert [e["type"] for e in events] == ["stage"]
    assert len(pulled) == 1 and closed == [True]
    assert run.parts == ["Staff take annual leave"]


def test_the_stream_ends_even_when_closing_its_source_fails() -> None:
    from tests.helpers.keepalive import with_keepalive

    class Source:
        def __init__(self) -> None:
            self.items = iter(["one"])

        def __iter__(self) -> Source:
            return self

        def __next__(self) -> str:
            return next(self.items)

        def close(self) -> None:
            raise RuntimeError("close failed")

    seen: list[object] = []
    done = threading.Event()

    def read() -> None:
        seen.extend(item for item in with_keepalive(Source(), 5.0) if item == "one")
        done.set()

    reader = threading.Thread(target=read, daemon=True)
    reader.start()
    # Before, the end marker was skipped and the reader waited for good.
    assert done.wait(5) and seen == ["one"]
