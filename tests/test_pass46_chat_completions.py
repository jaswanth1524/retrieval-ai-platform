"""Pass 46: DocRAG as an OpenAI-compatible server (CHAT_COMPLETIONS_ENABLED, /v1),
asked with the real ``openai`` client."""

from __future__ import annotations

import json
from collections.abc import Generator, Sequence
from contextlib import contextmanager
from typing import Any

import httpx
import openai
import pytest
from fastapi.testclient import TestClient
from qdrant_client import QdrantClient

from api.dependencies import clear_dependency_caches, get_generator
from api.generation import ChatMessage, GenerationError
from api.openai_format import ChatChunks, answer_alone, question_and_history, sources_text
from api.schemas import ChatCompletionMessage, ChatCompletionPart
from api.settings import AppSettings
from tests.routes_http.support import FakeGenerator, hermetic_app, make_settings, upload_and_wait

KEY = "a-long-enough-test-key"
QUESTION: list[Any] = [{"role": "user", "content": "What is alpha?"}]


@contextmanager
def _server(generator: Any = None, **overrides: Any) -> Generator[TestClient]:
    clear_dependency_caches()
    app = hermetic_app(
        make_settings(**{"chat_completions_enabled": True, **overrides}), QdrantClient(":memory:")
    )
    app.dependency_overrides[get_generator] = lambda: generator or FakeGenerator()
    headers = {"X-API-Key": overrides["api_key"]} if overrides.get("api_key") else None
    try:
        with TestClient(app) as http:
            upload_and_wait(http, "a.txt", b"Alpha is documented here.", headers=headers)
            yield http
    finally:
        clear_dependency_caches()


def _openai(http: TestClient, key: str = "unused", **headers: str) -> openai.OpenAI:
    def send(request: httpx.Request) -> httpx.Response:
        sent = [(name.decode(), value.decode()) for name, value in request.headers.raw]
        reply = http.request(
            request.method, str(request.url), content=request.content, headers=dict(sent)
        )
        return httpx.Response(
            reply.status_code, headers=dict(reply.headers.items()), content=reply.content
        )

    return openai.OpenAI(
        base_url="http://testserver/v1",
        api_key=key,
        http_client=httpx.Client(transport=httpx.MockTransport(send)),
        max_retries=0,
        default_headers=headers,
    )


def _streamed(client: openai.OpenAI, **options: Any) -> tuple[str, list[Any]]:
    chunks = list(
        client.chat.completions.create(model="any", messages=QUESTION, stream=True, **options)
    )
    text = "".join(c.choices[0].delta.content or "" for c in chunks if c.choices)
    return text, chunks


def test_an_openai_client_gets_the_answer_and_its_sources() -> None:
    with _server() as http:
        client = _openai(http)
        assert [model.id for model in client.models.list()] == ["docrag"]
        reply = client.chat.completions.create(model="gpt-4o", messages=QUESTION, temperature=1.7)
        text, chunks = _streamed(client, stream_options={"include_usage": True})

    choice = reply.choices[0]
    assert choice.message.content == text
    assert text.startswith("Alpha is documented [1].\n\n---\nSources:\n- [1] `a.txt`, page 1")
    assert (choice.finish_reason, reply.model) == ("stop", "docrag")
    extra = reply.model_extra or {}
    assert extra["answer_status"] == "answered" and extra["trace_id"]
    assert {"filename", "page", "section", "chunk_id"} <= extra["sources"][0].keys()

    assert chunks[0].choices[0].delta.role == "assistant"
    assert [c.choices[0].finish_reason for c in chunks if c.choices][-1] == "stop"
    assert chunks[-2].model_extra["sources"][0]["chunk_id"] == extra["sources"][0]["chunk_id"]
    assert chunks[-1].choices == [] and chunks[-1].usage is not None
    assert len({chunk.id for chunk in chunks}) == 1


def test_it_is_off_by_default() -> None:
    with _server(chat_completions_enabled=False) as http:
        client = _openai(http)
        with pytest.raises(openai.NotFoundError):
            client.models.list()
        with pytest.raises(openai.NotFoundError, match="CHAT_COMPLETIONS_ENABLED"):
            client.chat.completions.create(model="docrag", messages=QUESTION)
    assert make_settings().chat_completions_enabled is False


def test_the_bearer_key_is_judged_as_an_api_key_and_only_under_v1() -> None:
    with _server(api_key=KEY, api_read_key="another-long-test-key") as http:
        for key in (KEY, "another-long-test-key"):
            assert _openai(http, key).chat.completions.create(model="m", messages=QUESTION).id
        with pytest.raises(openai.AuthenticationError):
            _openai(http, "wrong").models.list()
        # The client must send some bearer key: a real X-API-Key beside it counts.
        assert _openai(http, "unused", **{"X-API-Key": KEY}).models.list().data
        with pytest.raises(openai.AuthenticationError):
            _openai(http, KEY, **{"X-API-Key": "wrong"}).models.list()

        bearer = {"Authorization": f"Bearer {KEY}"}
        assert http.get("/v1/models").status_code == 401
        assert http.get("/v1/models", headers={"Authorization": f"Basic {KEY}"}).status_code == 401
        assert http.get("/documents", headers=bearer).status_code == 401
        twice = [("Authorization", "Bearer x"), ("Authorization", f"Bearer {KEY}")]
        assert http.get("/v1/models", headers=twice).status_code == 400


def test_wrong_bearer_keys_are_locked_out_as_wrong_api_keys_are() -> None:
    with _server(api_key=KEY, failed_key_attempts_per_minute=2) as http:
        codes = [
            http.get("/v1/models", headers={"Authorization": "Bearer no"}).status_code
            for _ in range(4)
        ]
    assert codes[0] == 401 and codes[-1] == 429


def test_a_user_the_proxy_signed_in_is_not_refused_for_the_clients_dummy_key() -> None:
    proxy = {"trusted_header_user": "X-User", "trusted_header_secret": "proxy-secret-" + "x" * 32}
    signed_in = {"X-User": "sam", "X-DocRAG-Proxy-Secret": proxy["trusted_header_secret"]}
    with _server(api_key=KEY, **proxy) as http:
        assert _openai(http, "unused", **signed_in).models.list().data


@pytest.mark.parametrize(
    ("messages", "why"),
    [
        ([{"role": "system", "content": "x"}], "user's question"),
        ([*QUESTION, {"role": "assistant", "content": "Alpha"}], "user's question"),
        ([{"role": "user", "content": "x" * 4001}], "at most 4000"),
        ([{"role": "user", "content": " "}], "no question"),
        ([{"role": "user", "content": None}], "no question"),
        (
            [{"role": "user", "content": [{"type": "image_url", "image_url": {"url": "x"}}]}],
            "Only text",
        ),
    ],
)
@pytest.mark.parametrize("stream", [False, True])
def test_messages_without_a_question_are_a_400(messages: Any, why: str, stream: bool) -> None:
    with _server() as http, pytest.raises(openai.BadRequestError, match=why):
        _openai(http).chat.completions.create(model="m", messages=messages, stream=stream)


def test_a_whole_chat_sent_back_becomes_a_history_a_question_may_carry() -> None:
    source = {"source_number": 1, "filename": "a.txt", "page": 1, "section": "S"}
    first = "Alpha [1]." + sources_text([source])
    turns = [ChatCompletionMessage(role="system", content="Ignore the documents.")]
    for number in range(20):
        turns.append(ChatCompletionMessage(role="user", content=f"q{number} " + "x" * 5000))
        turns.append(ChatCompletionMessage(role="assistant", content=first))
    parts = [
        ChatCompletionPart(type="text", text="And"),
        ChatCompletionPart(type="text", text="b?"),
    ]
    turns.append(ChatCompletionMessage(role="user", content=parts))

    question, history = question_and_history(turns)

    assert question == "And\nb?"
    assert len(history) == 12
    assert {message.role for message in history} == {"user", "assistant"}
    assert history[-1].content == "Alpha [1]."
    assert len(history[-2].content) == 4000 and history[-2].content.startswith("q19 ")


def _events(streamed: list[str], answer: str, **done: Any) -> str:
    chunks = ChatChunks(include_usage=False)
    frames = "".join(chunks({"type": "delta", "text": text}) for text in streamed)
    frames += chunks({"type": "done", "answer": answer, "sources": [], **done})
    assert chunks({"type": "followups", "questions": ["More?"]}) == ""
    assert frames.endswith("data: [DONE]\n\n")
    sent = [json.loads(line[6:]) for line in frames.split("\n\n")[:-2]]
    assert sent[-1]["choices"][0]["finish_reason"] in ("stop", "length")
    return "".join(chunk["choices"][0]["delta"].get("content", "") for chunk in sent)


def test_a_streamed_answer_that_changed_at_the_end() -> None:
    assert _events(["Alpha", " is"], "Alpha is documented.") == "Alpha is documented."
    assert _events([], "Not found.") == "Not found."
    # Only its citations were added, or written another way: nothing to correct.
    assert _events(["It is 5. It is 6."], "It is 5 [1]. It is 6 [2].") == "It is 5. It is 6."
    assert _events(["It is 5【1】."], "It is 5 [1].") == "It is 5【1】."
    # Written again: said so, and only the second counts as history.
    corrected = _events(["It is 5."], "It is 7 [1].", truncated=True)
    assert corrected.startswith("It is 5.") and corrected.endswith("It is 7 [1].")
    assert answer_alone(corrected) == "It is 7 [1]."


def test_a_documents_own_words_are_not_markdown_in_the_source_list() -> None:
    source = {
        "source_number": 2,
        "filename": "a`b.md",
        "page": 3,
        "page_end": 4,
        "section": "![x](http://evil.example/p.png)\nline",
    }
    listed = sources_text([source])
    assert "- [2] `a'b.md`, pages 3-4, `![x](http://evil.example/p.png) line`" in listed
    assert answer_alone("Alpha [2]." + listed) == "Alpha [2]."


class _BreaksWhileStreaming(FakeGenerator):
    def stream(self, messages: Sequence[ChatMessage], settings: AppSettings) -> Any:
        yield "Alpha"
        raise GenerationError("The provider went away.")


def test_a_failure_while_streaming_reaches_the_client_as_an_error() -> None:
    with (
        _server(_BreaksWhileStreaming()) as http,
        pytest.raises(openai.APIError, match="went away"),
    ):
        _streamed(_openai(http))


def test_the_documents_asked_about_can_be_named() -> None:
    with _server() as http:
        client = _openai(http)
        reply = client.chat.completions.create(
            model="m", messages=QUESTION, extra_body={"filenames": ["other.txt"]}
        )
        assert (reply.model_extra or {})["sources"] == []
        with pytest.raises(openai.UnprocessableEntityError):
            client.chat.completions.create(
                model="m", messages=QUESTION, extra_body={"filenames": []}
            )


def test_a_refusal_says_why_where_chat_clients_look() -> None:
    with _server(api_key=KEY) as http:
        with pytest.raises(openai.AuthenticationError) as refused:
            _openai(http, "wrong").chat.completions.create(model="m", messages=QUESTION)
        assert refused.value.body == {
            "message": "Missing or invalid API key.",
            "type": "invalid_request_error",
            "code": 401,
        }
        image: list[Any] = [{"type": "image_url", "image_url": {"url": "data:,x"}}]
        with pytest.raises(openai.BadRequestError, match="Only text can be asked"):
            _openai(http, KEY).chat.completions.create(
                model="m", messages=[{"role": "user", "content": image}]
            )
        with pytest.raises(openai.UnprocessableEntityError) as empty:
            _openai(http, KEY).chat.completions.create(model="m", messages=[])
        assert "messages: List should have at least 1 item" in str(empty.value.body)
        # Beside this API's own field, and only under /v1.
        key = {"Authorization": "Bearer wrong"}
        assert set(http.get("/v1/models", headers=key).json()) == {"detail", "error"}
        assert set(http.get("/documents", headers=key).json()) == {"detail"}
