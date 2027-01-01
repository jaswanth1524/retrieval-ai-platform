from __future__ import annotations

from typing import Any

from api.answer_cache import (
    AnswerCache,
    CachedAnswer,
    answer_cache_key,
)
from api.corpus import bump_corpus_generation, changed_since, corpus_generation
from api.settings import AppSettings
from tests.factories import make_test_settings


def _settings(**overrides: Any) -> AppSettings:
    return make_test_settings(**overrides)


def _answer(text: str) -> CachedAnswer:
    return CachedAnswer(answer=text, sources=(), trace_id=None)


def test_the_key_ignores_case_whitespace_and_scope_order() -> None:
    settings = _settings()

    assert answer_cache_key("What is  DocRAG?", settings, ["b.md", "a.md"]) == answer_cache_key(
        "what is docrag?", settings, ["a.md", "b.md"]
    )


def test_the_key_changes_with_anything_that_changes_the_answer() -> None:
    base = answer_cache_key("q", _settings(), None)

    assert answer_cache_key("q", _settings(), ["a.md"]) != base
    assert answer_cache_key("q", _settings(), None, ["legal"]) != base
    assert answer_cache_key("q", _settings(llm_temperature=0.7), None) != base
    assert answer_cache_key("q", _settings(llm_model="other"), None) != base
    assert answer_cache_key("q", _settings(max_context_chunks=3), None) != base


def test_a_corpus_change_invalidates_every_key() -> None:
    settings = _settings()
    before = answer_cache_key("q", settings, None)

    bump_corpus_generation()

    assert answer_cache_key("q", settings, None) != before


def test_a_change_in_one_workspace_keeps_the_others_answers() -> None:
    """Every ingest anywhere used to move one process-wide counter, so an upload to one
    workspace emptied every workspace's cached answers."""

    default = _settings()
    other = default.model_copy(update={"qdrant_collection": "docrag_chunks__ws_legal"})
    default_key, other_key = (
        answer_cache_key("q", default, None),
        answer_cache_key("q", other, None),
    )

    bump_corpus_generation(["a.md"], collection=other.qdrant_collection)

    assert answer_cache_key("q", default, None) == default_key
    assert answer_cache_key("q", other, None) != other_key


def test_changed_since_is_per_collection() -> None:
    start_a, start_b = corpus_generation("a"), corpus_generation("b")

    bump_corpus_generation(["x.md"], collection="a")
    bump_corpus_generation(["y.md"], collection="b")

    assert changed_since(start_a, "a") == frozenset({"x.md"})
    assert changed_since(start_b, "b") == frozenset({"y.md"})
    assert changed_since(corpus_generation("a"), "a") == frozenset()
    # A bump naming no collection reaches them all, and names nothing.
    bump_corpus_generation()
    assert changed_since(start_b, "b") is None
    # A collection deleted and made again never reuses a generation it had.
    assert corpus_generation("new") > start_a


def test_least_recently_used_entries_are_evicted_past_the_cap() -> None:
    cache = AnswerCache(max_entries=2, ttl_seconds=60)
    cache.put(("a",), _answer("A"))
    cache.put(("b",), _answer("B"))
    assert cache.get(("a",)) is not None  # "a" is now the most recently used

    cache.put(("c",), _answer("C"))

    assert cache.get(("b",)) is None
    assert cache.get(("a",)) is not None
    assert len(cache) == 2


def test_entries_expire_after_the_ttl() -> None:
    now = [0.0]
    cache = AnswerCache(max_entries=4, ttl_seconds=10, clock=lambda: now[0])
    cache.put(("a",), _answer("A"))

    now[0] = 9.0
    assert cache.get(("a",)) is not None
    now[0] = 20.0
    assert cache.get(("a",)) is None


def test_cache_key_tags_ignore_letter_case() -> None:
    """Tags match stored tags case-insensitively, so the cache must not split one
    answer into an entry per spelling."""

    settings = _settings()
    assert answer_cache_key("q", settings, None, ["Finance"]) == answer_cache_key(
        "q", settings, None, ["finance"]
    )


def test_discard_leaves_a_newer_answer_stored_under_the_same_key() -> None:
    from api.answer_cache import CachedAnswer

    cache = AnswerCache(max_entries=4, ttl_seconds=60)
    first = CachedAnswer.__new__(CachedAnswer)
    newer = CachedAnswer.__new__(CachedAnswer)
    key = ("k",)
    cache.put(key, first)
    cache.put(key, newer)
    assert cache.discard(key, first) is False
    assert cache.get(key) is newer
    assert cache.discard(key, newer) is True
    assert cache.get(key) is None
