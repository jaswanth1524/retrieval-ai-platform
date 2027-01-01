"""Pass 29: latency and memory — sorted ingest batches, the Ollama preload, the bench."""

from __future__ import annotations

import pytest


def test_share_ids_never_start_with_a_dash(monkeypatch: pytest.MonkeyPatch) -> None:
    """`docrag shares show <id>` read an id starting with "-" as an option (a CI flake)."""

    from api import shares

    tokens = iter(["-starts-with-dash", "_fine-token"])
    monkeypatch.setattr(shares.secrets, "token_urlsafe", lambda _n: next(tokens))
    assert shares.new_share_id() == "_fine-token"
