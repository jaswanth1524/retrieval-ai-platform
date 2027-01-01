"""Continuing an answer that was cut off: what is kept, searched, traced, refused and said."""

from __future__ import annotations

from collections.abc import Iterator, Sequence
from types import SimpleNamespace
from typing import Any

import pytest
from fastapi.testclient import TestClient
from qdrant_client import QdrantClient

from api.dependencies import clear_dependency_caches, get_generator
from api.generation import ChatMessage
from api.llm import reset_finish_reason
from api.pipeline import IngestService
from api.repository import VectorRepository
from api.reranking import RerankedChunk
from api.settings import AppSettings
from tests.factories import make_test_settings
from tests.helpers.answers import (
    LEAVE_DOC,
    CutOff,
    answering_client,
    one_document_pipeline,
    sse_events,
)
from tests.helpers.traces import cut_off_trace
from tests.routes_http.support import hermetic_app, upload_and_wait
from tests.routes_http.support import make_settings as route_settings
from tests.test_pipeline import (
    FakeGenerator,
    StaticEmbeddingProvider,
    make_embedding,
    make_settings,
)


def test_a_cut_off_answer_is_continued_with_citations_over_the_whole_text() -> None:
    from fastapi.testclient import TestClient

    from api.dependencies import clear_dependency_caches, get_generator
    from api.llm import reset_finish_reason
    from tests.routes_http.support import hermetic_app, upload_and_wait
    from tests.routes_http.support import make_settings as route_settings

    class _CutOnce:
        def __init__(self) -> None:
            self.calls: list[list[ChatMessage]] = []

        def complete(self, messages: Sequence[ChatMessage], settings: AppSettings) -> str:
            return "unused"

        def stream(self, messages: Sequence[ChatMessage], settings: AppSettings):  # type: ignore[no-untyped-def]
            self.calls.append(list(messages))
            if len(self.calls) == 1:
                yield "Alpha is documented [1] and"
                reset_finish_reason("length")
            else:
                yield " beta follows it [1]."  # a model continuing writes its space
                reset_finish_reason("stop")

    generator = _CutOnce()
    clear_dependency_caches()
    app = hermetic_app(route_settings(citation_retry_enabled=False), QdrantClient(":memory:"))
    app.dependency_overrides[get_generator] = lambda: generator
    with TestClient(app) as client:
        assert upload_and_wait(client, "guide.txt", b"Intro\nalpha beta")["state"] == "done"
        first = sse_events(client.post("/questions/stream", json={"question": "alpha?"}).text)
        done = next(e for e in first if e["type"] == "done")
        assert done["truncated"] is True

        refused = client.post("/questions/continue", json={"trace_id": "nope"})
        assert refused.status_code == 404
        rest = sse_events(
            client.post("/questions/continue", json={"trace_id": done["trace_id"]}).text
        )
        finished = next(e for e in rest if e["type"] == "done")
        assert finished["answer"] == "Alpha is documented [1] and beta follows it [1]."
        assert finished["truncated"] is False
        assert [s["filename"] for s in finished["sources"]] == ["guide.txt"]
        # The model (Ollama: it continues a trailing assistant message) saw its prompt
        # and its answer so far, to carry on from.
        sent = generator.calls[1]
        assert sent[-1] == {"role": "assistant", "content": "Alpha is documented [1] and"}
        assert sent[:-1] == generator.calls[0]
        # The continued answer isn't cut off: continuing it again is refused.
        again = client.post("/questions/continue", json={"trace_id": finished["trace_id"]})
        assert again.status_code == 409
    clear_dependency_caches()


def test_continuing_rebuilds_from_the_original_prompt_and_drops_a_restart() -> None:
    from api.pipeline import (
        CONTINUE_INSTRUCTION,
        base_prompt,
        continuation_messages,
        drop_restart,
    )

    base: list[ChatMessage] = [
        {"role": "system", "content": "s"},
        {"role": "user", "content": "q"},
    ]
    prefill = continuation_messages(base, "Alpha is ", make_test_settings(llm_provider="ollama"))
    assert prefill[-1] == {"role": "assistant", "content": "Alpha is"}
    asked = continuation_messages(
        base, "Alpha is", make_test_settings(llm_provider="openai", openai_api_key="k")
    )
    assert asked[-1] == {"role": "user", "content": CONTINUE_INSTRUCTION}
    # Continuing a continued answer starts again from the original prompt.
    assert base_prompt(prefill) == base and base_prompt(asked) == base

    before = "The travel policy rules are: book flights fourteen days ahead [1]. Economy"
    restarted = before + " class is the default [1]."
    assert drop_restart(before, restarted) == " class is the default [1]."
    assert drop_restart(before, " class is the default.") == " class is the default."


def test_a_prefilled_continuation_is_joined_as_written() -> None:
    from api.pipeline import join_continuation

    assert join_continuation("cited as [", "2].", prefilled=True) == "cited as [2]."
    assert join_continuation("business class ", " is allowed", prefilled=True) == (
        "business class is allowed"
    )
    assert join_continuation("business class", "is allowed") == "business class is allowed"


def test_only_a_questions_answer_can_be_continued_and_a_continuation_is_not_logged() -> None:
    import dataclasses

    import pytest

    from api.pipeline import ContinueRefused
    from api.query_log import QueryLogSink

    class _Truncating(FakeGenerator):
        def complete(self, messages: Sequence[ChatMessage], settings: AppSettings) -> str:
            from api.llm import reset_finish_reason

            reply = super().complete(messages, settings)
            reset_finish_reason("length")
            return reply

    class _Traces:
        def __init__(self) -> None:
            self.traces: list = []  # type: ignore[type-arg]

        def add(self, trace) -> None:  # type: ignore[no-untyped-def]
            self.traces.append(trace)

    pipeline = one_document_pipeline(
        _Truncating("Alpha is documented [1] and"), followups_enabled=False
    )
    traces = _Traces()
    pipeline._trace_store = traces  # type: ignore[assignment]
    answer = pipeline.answer("alpha")
    trace = traces.traces[-1]
    assert answer.truncated and trace.kind == "question"
    pipeline.continuable(trace.trace_id, trace, pipeline._settings)

    summary = dataclasses.replace(trace, kind="summary")
    with pytest.raises(ContinueRefused) as refused:
        pipeline.continuable(summary.trace_id, summary, pipeline._settings)
    assert refused.value.status_code == 409

    class _Store:
        def __init__(self) -> None:
            self.rows: list = []  # type: ignore[type-arg]

        def add(self, row) -> None:  # type: ignore[no-untyped-def]
            self.rows.append(row)

    store = _Store()
    sink = QueryLogSink(store)  # type: ignore[arg-type]
    sink.add(trace)
    sink.add(dataclasses.replace(trace, trace_id="t2", continues=trace.trace_id))
    assert len(store.rows) == 1


def test_auto_continue_finishes_a_cut_off_answer_in_the_same_stream() -> None:
    import json as _json
    from collections.abc import Sequence as _Seq

    from fastapi.testclient import TestClient

    from api.dependencies import clear_dependency_caches, get_generator
    from api.generation import ChatMessage as _Msg
    from api.llm import reset_finish_reason
    from api.settings import AppSettings as _Settings
    from tests.routes_http.support import hermetic_app, upload_and_wait
    from tests.routes_http.support import make_settings as route_settings

    class _CutTwice:
        def __init__(self, parts: list[str]) -> None:
            self.parts = parts
            self.calls: list[list[_Msg]] = []

        def complete(self, messages: _Seq[_Msg], settings: _Settings) -> str:
            return "unused"

        def stream(self, messages: _Seq[_Msg], settings: _Settings):  # type: ignore[no-untyped-def]
            self.calls.append(list(messages))
            part = self.parts[len(self.calls) - 1]
            yield part
            reset_finish_reason("length" if len(self.calls) < len(self.parts) else "stop")

    def ask(generator: _CutTwice, **settings: object) -> tuple[list[dict[str, object]], _CutTwice]:
        clear_dependency_caches()
        app = hermetic_app(
            route_settings(citation_retry_enabled=False, **settings),
            __import__("qdrant_client").QdrantClient(":memory:"),
        )
        app.dependency_overrides[get_generator] = lambda: generator
        with TestClient(app) as client:
            upload_and_wait(client, "guide.txt", b"Intro\nalpha beta gamma")
            text = client.post("/questions/stream", json={"question": "alpha?"}).text
        clear_dependency_caches()
        events = [_json.loads(line[6:]) for line in text.splitlines() if line.startswith("data: ")]
        return events, generator

    parts = ["Alpha is documented [1] and", " beta follows [1] and", " gamma ends it [1]."]
    events, generator = ask(_CutTwice(parts), auto_continue_max=2)
    done = next(e for e in events if e["type"] == "done")
    assert done["answer"] == "Alpha is documented [1] and beta follows [1] and gamma ends it [1]."
    assert done["truncated"] is False
    assert [e.get("stage") for e in events if e["type"] == "stage"].count("continuing") == 2
    streamed = "".join(str(e["text"]) for e in events if e["type"] == "delta")
    assert streamed == done["answer"]
    # Ollama continues a trailing assistant message: the answer so far, as sent.
    assert generator.calls[2][-1]["content"] == "Alpha is documented [1] and beta follows [1] and"

    # Off (the default), or past its limit: the reader is left to press Continue.
    events, _ = ask(_CutTwice(parts))
    assert next(e for e in events if e["type"] == "done")["truncated"] is True
    events, _ = ask(_CutTwice(parts), auto_continue_max=1)
    done = next(e for e in events if e["type"] == "done")
    assert done["truncated"] is True and done["answer"].endswith("beta follows [1] and")

    # Asked in words (hosted OpenAI): a model that starts over has the repeat dropped.
    restart = [
        "Alpha is documented here in full [1] and",
        "Alpha is documented here in full [1] and beta [1].",
    ]
    events, generator = ask(
        _CutTwice(restart), auto_continue_max=1, llm_provider="openai", openai_api_key="k"
    )
    done = next((e for e in events if e["type"] == "done"), events[-1])
    assert done["answer"] == "Alpha is documented here in full [1] and beta [1].", events


_DOC = (
    b"Leave\nStaff take annual leave by asking their manager in writing first. "
    b"Requests go through the portal and are answered within a week by the team. "
    b"The allowance is 42 days for every member of staff after the first year."
)


def test_a_continued_answers_passages_get_back_the_neighbour_text_the_prompt_had() -> None:
    from api.answer_stream import _with_neighbour_text
    from api.citations import unsupported_numbers

    settings = make_settings(chunk_size_tokens=20, chunk_overlap_tokens=0)
    repository = VectorRepository(QdrantClient(":memory:"))

    class _Each(StaticEmbeddingProvider):
        def embed_texts(self, texts: Sequence[str]) -> list[Any]:
            return [make_embedding(1.0) for _ in texts]

    IngestService(repository, _Each([]), settings).ingest("leave.txt", _DOC)
    payloads = repository.chunks_for_filename(settings, "leave.txt")
    assert len(payloads) >= 3
    holder = next(i for i, p in enumerate(payloads) if "42" in str(p["text"]))
    middle = payloads[holder - 1]  # the passage just before the one stating the figure
    chunk = RerankedChunk(
        point_id=str(middle["point_id"]) if "point_id" in middle else "p1",
        filename="leave.txt",
        page=1,
        section="Leave",
        chunk_id=str(middle["chunk_id"]),
        text=str(middle["text"]),
        retrieval_score=1.0,
        rerank_score=1.0,
        chunk_ordinal=int(middle["chunk_ordinal"]),  # type: ignore[call-overload]
    )
    answer = "The allowance is 42 days [1]."
    # Rebuilt from the passage alone (before the fix), the neighbour's "42" is unsupported.
    assert unsupported_numbers(answer, [chunk]) == 1

    def _trace(expanded: bool) -> Any:
        candidate = SimpleNamespace(point_id=chunk.point_id, neighbor_expanded=expanded)
        return SimpleNamespace(candidates=[candidate])

    trace = _trace(True)
    widened = _with_neighbour_text([chunk], trace, repository, settings)
    assert widened[0].expanded_text and "42 days" in widened[0].expanded_text
    assert unsupported_numbers(answer, widened) == 0
    # A passage the first prompt didn't widen is left as it was.
    kept = _with_neighbour_text([chunk], _trace(False), repository, settings)
    assert kept[0].expanded_text is None


def test_a_stopped_answer_keeps_its_prompt_and_can_be_continued() -> None:
    from api.pipeline import IngestService, RagPipeline
    from tests.test_pipeline import FakeReranker, ListTraceStore

    class _Slow:
        def complete(self, messages: Sequence[Any], settings: AppSettings) -> str:
            return "unused"

        def stream(self, messages: Sequence[Any], settings: AppSettings) -> Any:
            yield "Alpha is documented"
            yield " and more"

    settings = make_settings()
    repository = VectorRepository(QdrantClient(":memory:"))
    IngestService(repository, StaticEmbeddingProvider([make_embedding(1.0)]), settings).ingest(
        "guide.txt", b"Intro\nalpha beta"
    )
    store = ListTraceStore()
    pipeline = RagPipeline(
        repository=repository,
        embedding_provider=StaticEmbeddingProvider([make_embedding(1.0)]),
        reranker=FakeReranker(),
        generator=_Slow(),
        settings=settings,
        trace_store=store,
    )
    stream = pipeline.answer_stream("alpha?", use_cache=False)
    for event in stream:
        if event["type"] == "delta":
            break
    stream.close()  # the reader pressed Stop
    trace = store.traces[-1]
    assert trace.status == "error" and trace.answer and trace.prompt_messages
    plan = pipeline.continuable(trace.trace_id, trace, settings)
    assert [c.filename for c in plan.chunks] == ["guide.txt"]


def test_continuing_with_a_provider_since_refused_is_a_400_before_the_stream() -> None:
    from fastapi.testclient import TestClient
    from qdrant_client import QdrantClient

    from api.dependencies import clear_dependency_caches, get_app_settings, get_generator
    from api.llm import reset_finish_reason
    from tests.helpers.answers import sse_events
    from tests.routes_http.support import hermetic_app, upload_and_wait
    from tests.routes_http.support import make_settings as route_settings

    class _Cut:
        def complete(self, messages: Sequence[Any], settings: AppSettings) -> str:
            return "unused"

        def stream(self, messages: Sequence[Any], settings: AppSettings) -> Any:
            yield "Alpha is documented [1] and"
            reset_finish_reason("length")

    clear_dependency_caches()
    settings = route_settings(citation_retry_enabled=False)
    app = hermetic_app(settings, QdrantClient(":memory:"))
    app.dependency_overrides[get_generator] = lambda: _Cut()
    with TestClient(app) as client:
        assert upload_and_wait(client, "guide.txt", b"Intro\nalpha beta")["state"] == "done"
        first = sse_events(client.post("/questions/stream", json={"question": "alpha?"}).text)
        done = next(e for e in first if e["type"] == "done")
        assert done["truncated"] is True
        # The operator has since moved to another provider and allows no other.
        app.dependency_overrides[get_app_settings] = lambda: settings.model_copy(
            update={"llm_provider": "openai_compatible", "allowed_request_providers": []}
        )
        refused = client.post("/questions/continue", json={"trace_id": done["trace_id"]})
        assert refused.status_code == 400
        assert "not allowed" in refused.json()["detail"]
    clear_dependency_caches()


def test_the_sync_route_continues_a_cut_off_answer_like_the_stream() -> None:
    from fastapi.testclient import TestClient
    from qdrant_client import QdrantClient

    from api.dependencies import clear_dependency_caches, get_generator
    from api.llm import reset_finish_reason
    from tests.routes_http.support import hermetic_app, upload_and_wait
    from tests.routes_http.support import make_settings as route_settings

    class _CutOnce:
        def __init__(self) -> None:
            self.calls = 0

        def complete(self, messages: Sequence[Any], settings: AppSettings) -> str:
            self.calls += 1
            if self.calls == 1:
                reset_finish_reason("length")
                return "Alpha is documented [1] and"
            reset_finish_reason("stop")
            return " beta follows it [1]."

        def stream(self, messages: Sequence[Any], settings: AppSettings) -> Any:
            yield self.complete(messages, settings)

    generator = _CutOnce()
    clear_dependency_caches()
    app = hermetic_app(
        route_settings(citation_retry_enabled=False, auto_continue_max=1, followups_enabled=False),
        QdrantClient(":memory:"),
    )
    app.dependency_overrides[get_generator] = lambda: generator
    with TestClient(app) as client:
        assert upload_and_wait(client, "guide.txt", b"Intro\nalpha beta")["state"] == "done"
        answer = client.post("/questions", json={"question": "alpha?"}).json()
        assert answer["answer"] == "Alpha is documented [1] and beta follows it [1]."
        assert answer["truncated"] is False
        assert generator.calls == 2
    clear_dependency_caches()


def test_an_answer_finished_before_a_later_step_failed_is_not_offered_to_continue(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from fastapi.testclient import TestClient
    from qdrant_client import QdrantClient

    from api.answer_stream import StreamingAnswers
    from api.dependencies import clear_dependency_caches, get_generator
    from tests.helpers.answers import sse_events
    from tests.routes_http.support import hermetic_app, upload_and_wait
    from tests.routes_http.support import make_settings as route_settings

    class _Done:
        def complete(self, messages: Sequence[Any], settings: AppSettings) -> str:
            return "Alpha is documented [1]."

        def stream(self, messages: Sequence[Any], settings: AppSettings) -> Any:
            yield "Alpha is documented [1]."

    def broken(self: Any, *args: Any, **kwargs: Any) -> Any:
        raise RuntimeError("the trace store fell over")
        yield  # pragma: no cover - a generator

    clear_dependency_caches()
    app = hermetic_app(route_settings(followups_enabled=False), QdrantClient(":memory:"))
    app.dependency_overrides[get_generator] = lambda: _Done()
    with TestClient(app) as client:
        assert upload_and_wait(client, "guide.txt", b"Intro\nalpha beta")["state"] == "done"
        monkeypatch.setattr(StreamingAnswers, "_stream_finish", broken)
        events = sse_events(client.post("/questions/stream", json={"question": "alpha?"}).text)
        trace_id = next(e for e in events if e["type"] == "sources")["trace_id"]
        assert any(e["type"] == "error" for e in events)
        refused = client.post("/questions/continue", json={"trace_id": trace_id})
        assert refused.status_code == 409
    clear_dependency_caches()


def test_an_empty_continuation_leaves_the_answer_cut_off() -> None:
    from api.continuation import AutoContinuing
    from api.llm import reset_finish_reason, stopped_at_token_limit
    from tests.factories import make_test_settings

    class _CutThenNothing:
        calls = 0

        def complete(self, messages: Any, settings: Any) -> str:
            type(self).calls += 1
            if type(self).calls == 1:
                reset_finish_reason("length")
                return "Staff take annual leave of"
            reset_finish_reason("stop")
            return "   "

        def stream(self, messages: Any, settings: Any) -> Any:
            yield ""

    settings = make_test_settings()
    text = AutoContinuing(_CutThenNothing(), 2).complete(
        [{"role": "user", "content": "leave?"}], settings
    )
    assert text == "Staff take annual leave of"
    assert stopped_at_token_limit()
    reset_finish_reason()


def test_a_continue_that_brings_nothing_leaves_the_answer_cut_off() -> None:
    from api.dependencies import get_generator
    from api.llm import reset_finish_reason

    class _CutThenNothing:
        calls = 0

        def complete(self, messages: Any, settings: Any) -> str:
            return "".join(self.stream(messages, settings))

        def stream(self, messages: Any, settings: Any) -> Any:
            type(self).calls += 1
            if type(self).calls == 1:
                yield "Staff take annual leave of 28 days [1] and"
                reset_finish_reason("length")
            else:
                reset_finish_reason("stop")

    with answering_client("unused", llm_auto_continue=0) as client:
        client.app.dependency_overrides[get_generator] = lambda: _CutThenNothing()
        assert upload_and_wait(client, "leave.txt", LEAVE_DOC)["state"] == "done"
        first = sse_events(client.post("/questions/stream", json={"question": "leave?"}).text)
        done = next(e for e in first if e["type"] == "done")
        assert done["truncated"] is True
        for _ in range(2):  # still cut off, so it can be continued again
            events = sse_events(
                client.post("/questions/continue", json={"trace_id": done["trace_id"]}).text
            )
            done = next(e for e in events if e["type"] == "done")
            assert done["truncated"] is True, done
    clear_dependency_caches()


_CUT = "Staff take annual leave of 28 days [1] after asking their manager"


def _continue_with(second: str, finish: str = "length") -> dict[str, Any]:
    """The done frame of continuing a cut-off answer when the model's second reply is
    ``second``, ending with finish reason ``finish``."""

    from api.dependencies import get_generator
    from api.llm import reset_finish_reason

    class _Cut:
        calls = 0

        def complete(self, messages: Any, settings: Any) -> str:
            return "".join(self.stream(messages, settings))

        def stream(self, messages: Any, settings: Any) -> Any:
            type(self).calls += 1
            text = _CUT if type(self).calls == 1 else second
            if text:
                yield text
            reset_finish_reason("length" if type(self).calls == 1 else finish)

    with answering_client("unused", llm_auto_continue=0) as client:
        client.app.dependency_overrides[get_generator] = lambda: _Cut()
        assert upload_and_wait(client, "leave.txt", LEAVE_DOC)["state"] == "done"
        first = sse_events(client.post("/questions/stream", json={"question": "leave?"}).text)
        done = next(e for e in first if e["type"] == "done")
        assert done["truncated"] is True
        events = sse_events(
            client.post("/questions/continue", json={"trace_id": done["trace_id"]}).text
        )
    clear_dependency_caches()
    return next(e for e in events if e["type"] == "done")


@pytest.mark.parametrize(
    ("second", "finish"),
    [
        ("", "length"),  # a reasoning model that spent the whole budget thinking
        ("after asking their manager", "length"),  # the cut words again (gpt-4o-mini)
        (_CUT, "length"),  # the whole answer again from the top
        ("after asking their manager", "stop"),  # a repeat that claims to be finished
    ],
)
def test_a_continue_that_adds_nothing_says_so(second: str, finish: str) -> None:
    done = _continue_with(second, finish)
    # Still cut off where it was (pass 23), and said to have added nothing, so a
    # client stops offering a Continue that would only do the same again.
    assert done["truncated"] is True
    assert done["nothing_added"] is True
    assert done["answer"].rstrip().endswith("their manager")


def test_a_continue_that_adds_text_is_not_marked() -> None:
    done = _continue_with(" in writing [1].")
    assert done["nothing_added"] is False
    assert done["answer"].rstrip().endswith("in writing [1].")


_CUT_IN_A_WORD = "Staff take annual leave of 28 days [1] after asking their"


class _FailsOnContinue:
    calls = 0

    def complete(self, messages: Any, settings: Any) -> str:
        return "".join(self.stream(messages, settings))

    def stream(self, messages: Any, settings: Any) -> Any:
        type(self).calls += 1
        if type(self).calls == 1:
            yield _CUT_IN_A_WORD
            reset_finish_reason("length")
            return
        yield " manager in"
        raise RuntimeError("provider went away")


def test_a_continue_that_fails_part_way_leaves_a_trace_to_continue_from() -> None:
    _FailsOnContinue.calls = 0
    with answering_client("unused", llm_auto_continue=0) as client:
        from api.dependencies import get_generator

        client.app.dependency_overrides[get_generator] = lambda: _FailsOnContinue()
        assert upload_and_wait(client, "leave.txt", LEAVE_DOC)["state"] == "done"
        first = sse_events(client.post("/questions/stream", json={"question": "leave?"}).text)
        done = next(e for e in first if e["type"] == "done")
        events = sse_events(
            client.post("/questions/continue", json={"trace_id": done["trace_id"]}).text
        )
        assert any(e["type"] == "error" for e in events)
        new_id = next(e for e in events if e["type"] == "sources")["trace_id"]
        trace = client.get(f"/traces/{new_id}").json()
        assert trace["status"] == "error"
        assert trace["answer"].endswith("their manager in")
        assert trace["truncated"] is True
        # Nothing of the parent's outcome: no citations or timings it never had.
        assert not trace.get("cited_source_numbers")
        assert trace.get("timings") is None
    clear_dependency_caches()


def test_another_keys_answer_cannot_be_continued() -> None:
    from api.answer_stream import StreamingAnswers
    from api.continuation import ContinueRefused

    holder = SimpleNamespace(_trace_store=object())
    settings = make_test_settings()
    with pytest.raises(ContinueRefused) as refused:
        StreamingAnswers.continuable(holder, "t1", cut_off_trace("alice"), settings, "bob")  # type: ignore[arg-type]
    assert refused.value.status_code == 404


@pytest.mark.parametrize(
    ("rest", "whole"),
    [
        # The cut was inside the sentence: the marker isn't left in the middle of it.
        (" 28 days after asking.", "Staff take annual leave of 28 days after asking [1]."),
        # It was at the sentence's end: the marker belongs there.
        (
            "\n- Requests go to their manager.",
            "Staff take annual leave of [1]\n- Requests go to their manager.",
        ),
        ("", "Staff take annual leave of [1]"),
    ],
)
def test_continue_goes_on_from_the_model_s_words_not_a_marker_added_at_the_cut(
    rest: str, whole: str
) -> None:
    """Live with qwen2.5: "with up to" was cut, got " [1]" as the sentence's citation,
    and went on "with up to [1]5 unused days"."""

    def same(answer: Any) -> str:  # both passages of the document say it
        return str(answer).replace("[2]", "[1]")

    class CutInASentence:
        def __init__(self) -> None:
            self.asked: list[str] = []

        def complete(self, messages: Any, settings: Any) -> str:
            return "".join(self.stream(messages, settings))

        def stream(self, messages: Any, settings: Any) -> Iterator[str]:
            if messages[-1]["role"] == "assistant":
                self.asked.append(messages[-1]["content"])
                yield rest
                reset_finish_reason("stop")
            else:
                yield "Staff take annual leave of"
                reset_finish_reason("length")

    clear_dependency_caches()
    app = hermetic_app(route_settings(followups_enabled=False), QdrantClient(":memory:"))
    generator = CutInASentence()
    app.dependency_overrides[get_generator] = lambda: generator
    with TestClient(app) as client:
        upload_and_wait(client, "leave.txt", LEAVE_DOC)
        first = client.post("/questions", json={"question": "How much annual leave?"}).json()
        assert first["citation_backfilled"] and same(first["answer"]).endswith("leave of [1]")
        reply = client.post("/questions/continue", json={"trace_id": first["trace_id"]})
        done = next(e for e in sse_events(reply.text) if e["type"] == "done")

    clear_dependency_caches()
    assert generator.asked == ["Staff take annual leave of"]
    assert same(done["answer"]) == whole


@pytest.mark.parametrize("came", ["", " 28"])
def test_a_continue_that_failed_part_way_can_be_continued_without_the_added_marker(
    came: str,
) -> None:
    """What a failed Continue leaves in the trace is gone on from too."""

    class FailsOnce:
        def __init__(self) -> None:
            self.asked: list[str] = []

        def complete(self, messages: Any, settings: Any) -> str:
            return "".join(self.stream(messages, settings))

        def stream(self, messages: Any, settings: Any) -> Iterator[str]:
            if messages[-1]["role"] != "assistant":
                yield "Staff take annual leave of"
                reset_finish_reason("length")
                return
            self.asked.append(messages[-1]["content"])
            if len(self.asked) == 1:
                yield came
                raise RuntimeError("the model went away")
            yield " days after asking." if came else " 28 days after asking."
            reset_finish_reason("stop")

    clear_dependency_caches()
    app = hermetic_app(route_settings(followups_enabled=False), QdrantClient(":memory:"))
    generator = FailsOnce()
    app.dependency_overrides[get_generator] = lambda: generator
    with TestClient(app) as client:
        upload_and_wait(client, "leave.txt", LEAVE_DOC)
        first = client.post("/questions", json={"question": "How much annual leave?"}).json()
        assert first["citation_backfilled"]
        failed = sse_events(
            client.post("/questions/continue", json={"trace_id": first["trace_id"]}).text
        )
        assert failed[-1]["type"] == "error"
        left = next(e["trace_id"] for e in failed if e["type"] == "sources")
        reply = client.post("/questions/continue", json={"trace_id": left})
        done = next(e for e in sse_events(reply.text) if e["type"] == "done")

    clear_dependency_caches()
    assert generator.asked == ["Staff take annual leave of", f"Staff take annual leave of{came}"]
    assert done["answer"].replace("[2]", "[1]") == (
        "Staff take annual leave of 28 days after asking [1]."
    )


def _continued(generator: CutOff, document: bytes = LEAVE_DOC, **asked: Any) -> dict[str, Any]:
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
            done = next(e for e in sse_events(reply.text) if e["type"] == "done")
            done["trace"] = client.get(f"/traces/{done['trace_id']}").json()
            return done
    finally:
        clear_dependency_caches()


@pytest.mark.parametrize(("continued", "retried"), [("stop", "length"), ("length", "stop")])
def test_a_continued_answer_ends_as_the_reply_that_was_kept(continued: str, retried: str) -> None:
    """The one kept is the citation retry's, which has a finish of its own: cut off, it
    was reported whole and Continue went away."""

    generator = CutOff(
        "Purple elephants dance",
        "Nothing cited here either.",  # the first answer's own retry, not kept
        (" across violet meadows.", continued),
        ("Staff get 28 [1]", retried),
    )
    done = _continued(generator, settings={"citation_retry_mode": "llm"})

    assert generator.calls == 4 and done["answer"].startswith("Staff get 28 [1]")
    assert done["truncated"] is done["trace"]["truncated"] is (retried == "length")


def test_a_continued_answers_trace_names_the_model_that_wrote_it() -> None:
    done = _continued(CutOff("Staff take annual leave of", " 28 days [1]."))
    assert done["trace"]["fallback_model"] == "the-other-model"


def test_a_continued_answer_is_held_to_the_pages_it_was_asked_about() -> None:
    document = b"# Leave\nStaff take 28 days of annual leave.\n\n# Trips\nA meal costs 45 euros."
    done = _continued(
        CutOff("Staff take 28 days [1].", " A day of annual leave costs 45 euros [1]."),
        document,
        section="Leave",
        settings={"answer_self_check": True, "min_section_words": 0, "context_neighbor_radius": 1},
    )
    (check,) = [c for c in done["verification"] if "45" in c["sentence"]]
    assert check["missing_numbers"] == ["45"]
