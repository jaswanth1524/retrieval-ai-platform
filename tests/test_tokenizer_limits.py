"""Counting tokens past a tokenizer's own limit."""

from __future__ import annotations

from typing import Any

import pytest

from api.chunking import HFTokenCounter
from tests.factories import make_test_settings


def test_tokens_past_a_tokenizers_own_limit_are_counted(monkeypatch: pytest.MonkeyPatch) -> None:
    from tokenizers import Tokenizer, models, pre_tokenizers

    cut = Tokenizer(models.WordLevel({"word": 0, "[UNK]": 1}, unk_token="[UNK]"))
    cut.pre_tokenizer = pre_tokenizers.Whitespace()
    cut.enable_truncation(8)
    cut.enable_padding(length=8, pad_token="[UNK]")

    class Loaded:
        @staticmethod
        def from_pretrained(name: str) -> Any:
            return cut

    monkeypatch.setattr("tokenizers.Tokenizer", Loaded)
    counter = HFTokenCounter("some/model")

    assert [counter.count("word " * n) for n in (3, 200)] == [3, 200]


def test_the_light_multilingual_model_is_known_to_read_128_tokens(
    caplog: pytest.LogCaptureFixture,
) -> None:
    light = "sentence-transformers/paraphrase-multilingual-MiniLM-L12-v2"
    make_test_settings(
        dense_embedding_model=light,
        embedding_model_tag="light",
        chunk_size_tokens=112,
        chunk_overlap_tokens=24,
    )
    assert "CHUNK_SIZE_TOKENS" not in caplog.text
    make_test_settings(
        dense_embedding_model=light, embedding_model_tag="light", chunk_size_tokens=448
    )
    assert "CHUNK_SIZE_TOKENS=448 is past the 128 tokens" in caplog.text
