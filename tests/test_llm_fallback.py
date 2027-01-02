"""LLM_FALLBACK_PROVIDER answers when the provider returns a 429 or a 5xx."""

from __future__ import annotations

import logging
from collections.abc import Iterator
from typing import Any

import pytest
from litellm import exceptions as litellm_exceptions

from api.llm import (
    GenerationError,
    LiteLLMGenerator,
    answer_cost_usd,
    begin_usage,
    fallback_model_used,
    note_fallback,
    was_degraded,
)
from api.prompt_cache import CachingGenerator, PromptCache
from tests.factories import make_test_settings

MESSAGES = [{"role": "user", "content": "q"}]


def _settings(**extra: Any) -> Any:
    return make_test_settings(
        llm_provider="openai_compatible",
        openai_compatible_base_url="http://primary.invalid/v1",
        openai_compatible_model="primary",
        llm_fallback_provider="ollama",
        llm_fallback_model="spare",
        **extra,
    )


def _error(kind: type[Exception]) -> Exception:
    return kind(message="nope", llm_provider="openai", model="primary")  # type: ignore[call-arg]


class _Client:
    def __init__(self, failure: Exception, after: int = 0) -> None:
        self.failure = failure
        self.after = after
        self.models: list[str] = []

    def __call__(self, **kwargs: Any) -> object:
        self.models.append(kwargs["model"])
        primary = kwargs["model"] == "openai/primary"
        if primary and not (kwargs.get("stream") and self.after):
            raise self.failure
        if not kwargs.get("stream"):
            return {"choices": [{"message": {"content": "spare answer"}}]}

        def chunks() -> Iterator[object]:
            yield {"choices": [{"delta": {"content": "spare answer"}}]}
            if primary:
                raise self.failure

        return chunks()


@pytest.mark.parametrize("stream", [False, True])
@pytest.mark.parametrize(
    "kind",
    [
        litellm_exceptions.RateLimitError,
        litellm_exceptions.ServiceUnavailableError,
        litellm_exceptions.InternalServerError,
    ],
)
def test_a_429_or_5xx_is_answered_by_the_fallback_and_not_cached(
    kind: type[Exception], stream: bool
) -> None:
    client = _Client(_error(kind))
    settings = _settings()
    cache = PromptCache(4, 60)
    generator = CachingGenerator(LiteLLMGenerator(settings, client), cache)
    begin_usage()
    if stream:
        text = "".join(generator.stream(MESSAGES, settings))  # type: ignore[arg-type]
    else:
        text = generator.complete(MESSAGES, settings)  # type: ignore[arg-type]
    assert text == "spare answer"
    assert client.models == ["openai/primary", "ollama_chat/spare"]
    assert fallback_model_used() == "ollama_chat/spare"
    # Neither cache keeps it: it would come back as the main model's.
    assert was_degraded() and len(cache) == 0


@pytest.mark.parametrize(
    "kind",
    [
        litellm_exceptions.AuthenticationError,
        litellm_exceptions.BadRequestError,
        litellm_exceptions.APIConnectionError,
        litellm_exceptions.Timeout,
    ],
)
def test_other_failures_are_not_sent_elsewhere(kind: type[Exception]) -> None:
    client = _Client(_error(kind))
    with pytest.raises(GenerationError):
        LiteLLMGenerator(_settings(), client).complete(MESSAGES, _settings())  # type: ignore[arg-type]
    assert client.models == ["openai/primary"]


def test_a_stream_that_has_begun_is_not_restarted_elsewhere() -> None:
    client = _Client(_error(litellm_exceptions.InternalServerError), after=1)
    settings = _settings()
    stream = LiteLLMGenerator(settings, client).stream(MESSAGES, settings)  # type: ignore[arg-type]
    assert next(stream) == "spare answer"
    with pytest.raises(GenerationError):
        list(stream)
    assert client.models == ["openai/primary"]


def test_a_provider_chosen_for_one_request_has_no_fallback() -> None:
    client = _Client(_error(litellm_exceptions.RateLimitError))
    server = make_test_settings(llm_provider="ollama", llm_fallback_provider="openai")
    asked = _settings()
    with pytest.raises(GenerationError):
        LiteLLMGenerator(server, client).complete(MESSAGES, asked)  # type: ignore[arg-type]
    assert client.models == ["openai/primary"]


def test_an_unusable_fallback_leaves_the_first_error() -> None:
    client = _Client(_error(litellm_exceptions.RateLimitError))
    settings = _settings().model_copy(
        update={"llm_fallback_provider": "anthropic", "anthropic_api_key": None}
    )
    with pytest.raises(GenerationError, match="rate limiting"):
        LiteLLMGenerator(settings, client).complete(MESSAGES, settings)  # type: ignore[arg-type]


def test_the_fallback_provider_is_checked_at_startup() -> None:
    with pytest.raises(ValueError, match="LLM_FALLBACK_PROVIDER"):
        make_test_settings(llm_fallback_provider="somewhere")


def test_an_answer_the_fallback_wrote_has_no_cost_estimate() -> None:
    # The usage is priced by the configured model, which didn't write it.
    priced = make_test_settings(
        llm_provider="openai", openai_api_key="k", openai_model="gpt-5-mini"
    )
    begin_usage()
    cost = answer_cost_usd(priced, (1000, 1000))
    assert cost is not None and cost > 0
    note_fallback("ollama_chat/spare")
    assert answer_cost_usd(priced, (1000, 1000)) is None


def test_a_provider_status_error_is_logged_on_one_line(
    caplog: pytest.LogCaptureFixture,
) -> None:
    import litellm

    from api.llm import _provider_failure

    busy = litellm.exceptions.ServiceUnavailableError(
        message="overloaded", llm_provider="openai", model="gpt-5-mini"
    )
    with caplog.at_level(logging.WARNING, logger="api.llm"):
        _provider_failure(busy)
        _provider_failure(RuntimeError("something unexpected"))
        # A connection failure carries a 500 too, but the provider never answered.
        _provider_failure(
            litellm.exceptions.APIConnectionError(
                message="unresolvable", llm_provider="openai", model="gpt-5-mini"
            )
        )
    status_record, other_record, connection_record = caplog.records
    # The fallback's everyday 429s and 5xx: what and which status, no traceback.
    assert status_record.exc_info is None
    assert "503" in status_record.getMessage()
    assert "ServiceUnavailableError" in status_record.getMessage()
    # Anything else keeps its traceback: it is a bug to look into.
    assert other_record.exc_info is not None
    assert connection_record.exc_info is not None
