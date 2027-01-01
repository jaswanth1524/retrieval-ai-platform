"""Each workspace's change history, kept apart from the others'."""

from __future__ import annotations


def test_a_big_import_in_one_workspace_keeps_anothers_change_history() -> None:
    from api.corpus import (
        _CHANGE_LOG_SIZE,
        bump_corpus_generation,
        changed_since,
        corpus_generation,
    )

    bump_corpus_generation(["a.md"], collection="pass33_quiet")
    before = corpus_generation("pass33_quiet")
    bump_corpus_generation(["b.md"], collection="pass33_quiet")
    for n in range(_CHANGE_LOG_SIZE + 10):
        bump_corpus_generation([f"{n}.md"], collection="pass33_busy")
    assert changed_since(before, "pass33_quiet") == frozenset({"b.md"})
    # The busy one's own oldest changes have left its log: not known.
    assert changed_since(before, "pass33_busy") is None
    # A bump naming no collection still counts for every one.
    bump_corpus_generation(None)
    assert changed_since(before, "pass33_quiet") is None


def test_a_deleted_workspace_drops_its_change_log_but_never_reuses_a_generation() -> None:
    from api import corpus

    corpus.bump_corpus_generation(["a.txt"], collection="gone_ws")
    before = corpus.corpus_generation("gone_ws")
    corpus.bump_corpus_generation(["b.txt"], collection="gone_ws")
    assert corpus.changed_since(before, "gone_ws") == {"b.txt"}
    corpus.forget_corpus("gone_ws")
    assert "gone_ws" not in corpus._changes
    after = corpus.corpus_generation("gone_ws")
    assert after > before
    # Cached from the old one: not known what changed, so it is never reused.
    assert corpus.changed_since(before, "gone_ws") is None
    assert corpus.changed_since(after, "gone_ws") == frozenset()
    # Created again: its own changes are tracked as before.
    corpus.bump_corpus_generation(["c.txt"], collection="gone_ws")
    assert corpus.changed_since(after, "gone_ws") == {"c.txt"}
