"""What a request to a Claude model may and must carry, by the model's name."""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any

import pytest

from api.claude_models import claude_version, prefill_refused, temperature_refused, thinks_unasked
from api.continuation import CONTINUE_INSTRUCTION, continuation_messages
from api.llm import ChatMessage, LiteLLMGenerator
from api.settings import AppSettings
from tests.factories import make_test_settings

BASE: list[ChatMessage] = [{"role": "system", "content": "s"}, {"role": "user", "content": "q"}]


@pytest.mark.parametrize(
    ("name", "version"),
    [
        ("claude-sonnet-5-5", (5, 5)),
        ("claude-opus-5", (5, 0)),
        ("claude-haiku-5-5", (5, 5)),
        ("claude-fable-5-2", (5, 2)),
        ("claude-opus-4-20250514", (4, 0)),  # a date, not version 4.20250514
        ("claude-haiku-4-5-20251001", (4, 5)),
        ("claude-sonnet-4-5@20250929", (4, 5)),
        ("anthropic/claude-sonnet-4-5-20250929", (4, 5)),
        ("us.anthropic.claude-opus-4-6-v1:0", (4, 6)),
        ("openrouter/anthropic/claude-sonnet-4.6", (4, 6)),
        ("claude-3-5-sonnet-20241022", (3, 5)),
        ("claude-3-opus-latest", (3, 0)),
        ("Claude-Opus-10-1", (10, 1)),
        ("claude-mythos-preview", None),
        ("claude-x", None),
        ("gpt-5-mini", None),
    ],
)
def test_the_version_is_read_from_the_name(name: str, version: tuple[int, int] | None) -> None:
    assert claude_version(name) == version


@pytest.mark.parametrize(
    ("name", "thinks", "no_prefill", "no_temperature"),
    [
        ("claude-sonnet-5-5", True, True, True),
        ("claude-opus-5-6", True, True, True),
        ("claude-sonnet-5", True, True, True),
        ("claude-opus-4-8", False, True, True),
        ("claude-sonnet-4-6", False, True, False),
        ("claude-sonnet-4-5-20250929", False, False, False),
        ("claude-x", False, True, True),  # unknown: nothing a newer one would refuse
        ("qwen2.5:14b", False, False, False),
        ("gpt-5-mini", False, False, False),
    ],
)
def test_what_each_version_does(
    name: str, thinks: bool, no_prefill: bool, no_temperature: bool
) -> None:
    assert thinks_unasked(name) is thinks
    assert prefill_refused(name) is no_prefill
    assert temperature_refused(name) is no_temperature


def _settings(model: str) -> AppSettings:
    return make_test_settings(
        llm_provider="anthropic",
        anthropic_api_key="k",
        anthropic_model=model,
        llm_max_tokens=512,
        reasoning_token_headroom=3072,
    )


@pytest.mark.parametrize("streamed", [False, True])
@pytest.mark.parametrize(
    ("model", "max_tokens", "temperature"),
    [("claude-opus-5-6", 3584, None), ("claude-sonnet-4-5-20250929", 512, 0.0)],
)
def test_the_request_has_room_to_think_and_no_refused_temperature(
    model: str, max_tokens: int, temperature: float | None, streamed: bool
) -> None:
    sent: list[dict[str, Any]] = []

    def client(**kwargs: Any) -> Any:
        sent.append(kwargs)
        said = SimpleNamespace(content="Hello")
        choice = SimpleNamespace(message=said, delta=said, finish_reason="stop")
        reply = SimpleNamespace(choices=[choice], usage=None)
        return iter([reply]) if streamed else reply

    settings = _settings(model)
    generator = LiteLLMGenerator(settings, completion_client=client)
    if streamed:
        assert "".join(generator.stream(BASE, settings)) == "Hello"
    else:
        assert generator.complete(BASE, settings) == "Hello"
    (request,) = sent
    assert request["max_tokens"] == max_tokens
    assert request.get("temperature") == temperature


def test_only_an_older_claude_is_continued_from_its_own_words() -> None:
    old = continuation_messages(BASE, "Alpha is ", _settings("claude-sonnet-4-5"))
    assert old[-1] == {"role": "assistant", "content": "Alpha is"}
    for model in ("claude-sonnet-5-5", "claude-opus-4-6", "claude-x"):
        asked = continuation_messages(BASE, "Alpha is", _settings(model))
        assert asked[-1] == {"role": "user", "content": CONTINUE_INSTRUCTION}
    # The same models behind an OpenAI-compatible gateway.
    gateway = make_test_settings(
        llm_provider="openai_compatible", openai_compatible_model="anthropic/claude-opus-5"
    )
    assert continuation_messages(BASE, "Alpha", gateway)[-1]["role"] == "user"
