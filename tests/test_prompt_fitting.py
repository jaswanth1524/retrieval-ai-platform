"""Fitting a prompt to the model's window, and noticing one that was cut."""

from __future__ import annotations

from typing import Any

import pytest

from api import llm
from api.generation import ChatMessage
from api.prompting import context_window_tokens
from tests.factories import make_test_settings


def test_an_openai_compatible_stream_asks_for_usage_and_drops_it_once_refused() -> None:
    from api.llm import LiteLLMGenerator

    calls: list[dict[str, object]] = []

    def client(**kwargs: object) -> object:
        calls.append(kwargs)
        if "stream_options" in kwargs:
            raise ValueError("unknown field: stream_options")
        return iter(())

    settings = make_test_settings(
        llm_provider="openai_compatible",
        openai_compatible_base_url="http://127.0.0.1:9/v1",
        openai_compatible_model="m",
    )
    generator = LiteLLMGenerator(settings, completion_client=client)
    list(generator.stream([{"role": "user", "content": "q"}], settings))
    list(generator.stream([{"role": "user", "content": "q"}], settings))
    assert ["stream_options" in call for call in calls] == [True, False, False]


def test_a_prompt_the_provider_read_far_less_of_is_flagged_and_not_cached() -> None:
    from api.llm import LiteLLMGenerator, begin_usage, was_prompt_cut

    long_text = " ".join(f"Fact {i}: item {i} costs {i * 7} euros." for i in range(400))
    messages: list[ChatMessage] = [
        {"role": "system", "content": "Answer from the facts."},
        {"role": "user", "content": long_text},
    ]

    def client(reported: int):  # type: ignore[no-untyped-def]
        def call(**kwargs: object) -> object:
            return {
                "choices": [{"message": {"content": "ok"}, "finish_reason": "stop"}],
                "usage": {"prompt_tokens": reported, "completion_tokens": 1},
            }

        return call

    settings = make_test_settings(
        llm_provider="openai_compatible",
        openai_compatible_base_url="http://127.0.0.1:9/v1",
        openai_compatible_model="m",
    )
    begin_usage()
    LiteLLMGenerator(settings, completion_client=client(200)).complete(messages, settings)
    assert was_prompt_cut()
    begin_usage()
    LiteLLMGenerator(settings, completion_client=client(6000)).complete(messages, settings)
    assert not was_prompt_cut()


def test_clip_text_survives_a_head_with_no_word_in_it() -> None:
    from api.prompting import clip_text

    assert clip_text("   " * 20 + "word", 10) == "…"
    assert clip_text("alpha beta gamma", 12) == "alpha beta…"
    assert clip_text("abcdefghijklmnop", 5) == "abcde…"


def test_a_padded_table_read_whole_is_not_taken_for_a_cut_prompt() -> None:
    # Measured on Ollama (qwen2.5, uncut): a table of "------------" cells reported 3921
    # tokens against a character estimate of 9226, space-padded cells 1021 against 5626;
    # at num_ctx 2048 both reported 1026 — a real cut, still flagged.
    from api.llm import LiteLLMGenerator, begin_usage, was_prompt_cut
    from tests.factories import make_test_settings

    def client(reported: int):  # type: ignore[no-untyped-def]
        def call(**kwargs: object) -> object:
            return {
                "choices": [{"message": {"content": "OK"}, "finish_reason": "stop"}],
                "usage": {"prompt_tokens": reported, "completion_tokens": 1},
            }

        return call

    settings = make_test_settings(
        llm_provider="openai_compatible",
        openai_compatible_base_url="http://127.0.0.1:9/v1",
        openai_compatible_model="m",
    )
    dashes = "\n".join("| " + " | ".join(["-" * 12] * 6) + " |" for _ in range(300))
    spaces = "\n".join("|" + " " * 40 + "|" + " " * 40 + "|" for _ in range(200))
    for body, uncut in ((dashes, 3921), (spaces, 1021)):
        messages = [{"role": "user", "content": body}]
        begin_usage()
        LiteLLMGenerator(settings, completion_client=client(uncut)).complete(messages, settings)
        assert not was_prompt_cut()
    begin_usage()
    messages = [{"role": "user", "content": dashes}]
    LiteLLMGenerator(settings, completion_client=client(1026)).complete(messages, settings)
    assert was_prompt_cut()


@pytest.mark.parametrize(
    ("held", "window"),
    [(8_192, 8_192), (16_384, 16_384), (32_768, 16_384), (None, 16_384)],
)
def test_prompts_are_fitted_to_the_window_the_model_really_got(
    monkeypatch: pytest.MonkeyPatch, held: int | None, window: int
) -> None:
    # Asked for more than a model reads, Ollama gives less and says nothing (40,000 asked
    # of qwen2.5 gave 32,768): the prompt lost its front, the grounding rules.
    monkeypatch.setattr(llm, "loaded_ollama_model", lambda _: (held, 1) if held else None)
    settings = make_test_settings(llm_provider="ollama", llm_model="llama3", ollama_num_ctx=16_384)
    llm.remember_ollama_window(settings)
    assert context_window_tokens(settings) == window
    other = make_test_settings(llm_provider="ollama", llm_model="qwen2.5", ollama_num_ctx=16_384)
    assert context_window_tokens(other) == 16_384  # one model's limit is not another's
    lower = settings.model_copy(update={"ollama_num_ctx": 4_096})
    assert context_window_tokens(lower) == 4_096


def test_a_window_left_to_ollama_is_not_asked_about(monkeypatch: pytest.MonkeyPatch) -> None:
    def never(_: Any) -> None:
        pytest.fail("Ollama was asked")

    monkeypatch.setattr(llm, "loaded_ollama_model", never)
    settings = make_test_settings(llm_provider="ollama", ollama_num_ctx=0)
    llm.remember_ollama_window(settings)
    assert context_window_tokens(settings) == 0
