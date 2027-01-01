"""Pass 47: half-indexed documents, backups, restarts and limited keys (each test fails on
the code before)."""

from __future__ import annotations

import io
import json
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import httpx
import pytest
from fastapi.testclient import TestClient
from qdrant_client import QdrantClient

from api.dependencies import clear_dependency_caches
from cli.__main__ import main as cli_main
from cli.client import DocragClient
from cli.document_commands import sync_tag
from tests.routes_http.support import (
    hermetic_app,
    make_settings,
)

# ---- A1: a half-indexed document isn't current --------------------------------------------


@pytest.fixture
def server(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[tuple[Any, QdrantClient]]:
    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path / "cache"))
    clear_dependency_caches()
    qdrant = QdrantClient(":memory:")
    with TestClient(hermetic_app(make_settings(), qdrant)) as http:
        yield DocragClient("http://testserver", None, http=http, sleep=lambda _: None), qdrant
    clear_dependency_caches()


def _run(client: DocragClient, *argv: str) -> tuple[int, str]:
    out = io.StringIO()
    return cli_main(list(argv), client=client, out=out), out.getvalue()


# ---- A2 and A3: what a drill and a copy found ----------------------------------------------


# ---- E1: a listing that failed once --------------------------------------------------------


# ---- A4, A5 and A6: a restart while something isn't there yet ------------------------------


# ---- A7: commands that deleted what they shouldn't ------------------------------------------


@pytest.mark.parametrize(
    "argv",
    [
        ("backup", "delete", "docrag-20260101-000000.zip", "--dry-run"),
        ("backup", "run", "--dry-run"),
        ("backup", "verify", "docrag-20260101-000000.zip", "--only", "a.txt"),
    ],
)
def test_backup_flags_of_restore_are_refused_elsewhere(
    argv: tuple[str, ...], capsys: pytest.CaptureFixture[str]
) -> None:
    sent: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        sent.append(f"{request.method} {request.url.path}")
        return httpx.Response(200, json={})

    client = DocragClient("http://srv", None, transport=httpx.MockTransport(handler))

    assert _run(client, *argv)[0] == 2
    assert sent == []
    assert "restore only" in capsys.readouterr().err


def test_a_failed_upload_does_not_make_a_document_the_syncs_own(
    server: tuple[DocragClient, QdrantClient], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    client, _ = server
    folder = tmp_path / "docs"
    folder.mkdir()
    (tmp_path / "guide.txt").write_text("Intro\nuploaded by hand")
    assert _run(client, "ingest", str(tmp_path / "guide.txt"))[0] == 0
    (folder / "guide.txt").write_bytes(b"\x00\x01\x02")  # not text: refused

    code, said = _run(client, "sync", str(folder), "--adopt", "--json")

    assert code == 1
    assert json.loads(said)["sent"] == 0
    assert sync_tag(folder) not in client.documents()["tags"].get("guide.txt", [])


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
