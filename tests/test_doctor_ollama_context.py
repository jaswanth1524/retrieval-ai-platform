"""The settings check names a context window that wastes memory or cuts prompts."""

from __future__ import annotations

from typing import Any

import httpx
import pytest

from api import doctor
from tests.factories import make_test_settings

_loaded = doctor._ollama_loaded  # the real one: tests/conftest.py stubs the module's name


def _findings(loaded: tuple[int, int] | None, **settings: Any) -> list[str]:
    found = doctor.diagnose(
        make_test_settings(llm_provider="ollama", **settings), ollama_loaded=lambda _: loaded
    )
    return [f.message for f in found if f.subject == "OLLAMA_NUM_CTX"]


def test_a_window_far_past_what_prompts_need_is_named_with_its_memory() -> None:
    (message,) = _findings((131_072, 23_073_149_416), ollama_num_ctx=0)
    assert "131,072" in message and "23 GB" in message


def test_a_window_too_small_for_a_full_prompt_is_named() -> None:
    (message,) = _findings((4_096, 5_000_000_000), ollama_num_ctx=0)
    assert "4,096" in message and "cuts its front" in message


@pytest.mark.parametrize(
    ("loaded", "num_ctx"), [((16_384, 8), 0), (None, 0), ((131_072, 23), 16_384)]
)
def test_nothing_is_said_otherwise(loaded: tuple[int, int] | None, num_ctx: int) -> None:
    assert _findings(loaded, ollama_num_ctx=num_ctx) == []


def test_a_window_smaller_than_the_one_asked_for_is_named() -> None:
    (message,) = _findings((8_192, 6_000_000_000), ollama_num_ctx=16_384)
    assert "8,192" in message and "16,384" in message and "OLLAMA_NUM_CTX=8192" in message


def test_the_loaded_model_is_read_from_ollama(monkeypatch: pytest.MonkeyPatch) -> None:
    reply: dict[str, Any] = {
        "models": [
            {"name": "other:latest", "context_length": 1, "size": 1},
            {"name": "qwen2.5:latest", "context_length": 32_768, "size": 9},
        ]
    }
    monkeypatch.setattr(
        doctor.httpx,
        "get",
        lambda url, **_: httpx.Response(200, json=reply, request=httpx.Request("GET", url)),
    )
    settings = make_test_settings(llm_provider="ollama", llm_model="qwen2.5")
    assert _loaded(settings) == (32_768, 9)
    del reply["models"][1]["context_length"]  # an older Ollama doesn't report it
    assert _loaded(settings) is None
