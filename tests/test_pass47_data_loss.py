"""Pass 47: half-indexed documents, backups, restarts and limited keys (each test fails on
the code before)."""

from __future__ import annotations

from pathlib import Path

import httpx
import pytest

from cli.client import DocragClient

# ---- A1: a half-indexed document isn't current --------------------------------------------


# ---- A2 and A3: what a drill and a copy found ----------------------------------------------


# ---- E1: a listing that failed once --------------------------------------------------------


# ---- A4, A5 and A6: a restart while something isn't there yet ------------------------------


# ---- A7: commands that deleted what they shouldn't ------------------------------------------


# ---- A8: a key for some workspaces and moves of the whole server ---------------------------


# ---- A9: the eval harness and another server's key -----------------------------------------


def test_the_eval_harness_never_falls_back_to_another_servers_key(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from eval import harness

    monkeypatch.setenv("DOCRAG_API_KEY", "production-key")
    monkeypatch.delenv("STAGING_KEY", raising=False)
    sent: list[str | None] = []

    class Recorder(DocragClient):
        def __init__(self, url: str, key: str | None = None) -> None:
            def handler(request: httpx.Request) -> httpx.Response:
                sent.append(request.headers.get("X-API-Key"))
                return httpx.Response(200, json={"queries": []})

            super().__init__(url, key, transport=httpx.MockTransport(handler))

    monkeypatch.setattr("cli.client.DocragClient", Recorder)
    harness.main(
        [
            "from-queries",
            "--server",
            "http://staging",
            "--key-env",
            "STAGING_KEY",
            "--output",
            str(tmp_path / "out.jsonl"),
        ]
    )

    assert sent and set(sent) == {None}
