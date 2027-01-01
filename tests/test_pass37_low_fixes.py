"""Pass 37, the low findings: key-file revocation, share TTL, terminal escapes, the
metrics key, MCP URL hosts, the manifest cap, readiness caching, bulk re-index, URL
refresh of identical bytes, ``X-Workspace: default``, verify's rate charge, the eval
arms, the robots fallback and the stream error's status."""

from __future__ import annotations

import io
import os
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from qdrant_client import QdrantClient

from api.dependencies import clear_dependency_caches
from tests.routes_http.support import hermetic_app
from tests.routes_http.support import make_settings as route_settings


@pytest.fixture(autouse=True)
def _fresh_caches() -> Any:
    clear_dependency_caches()
    yield
    clear_dependency_caches()


def test_a_key_swapped_in_place_with_its_timestamp_kept_is_revoked(tmp_path: Path) -> None:
    from api.keys import clear_key_file_cache, key_ring, key_table

    path = tmp_path / "keys.toml"
    path.write_text(key_table("alice", "key-one", "full", ["*"]))
    stamp = path.stat().st_mtime_ns
    clear_key_file_cache()
    assert key_ring(str(path)).match(b"key-one") is not None

    # `cp -p` / `rsync -a`: another sha256 (same size), the old modification time.
    path.write_text(key_table("alice", "key-two", "full", ["*"]))
    os.utime(path, ns=(stamp, stamp))
    assert key_ring(str(path)).match(b"key-one") is None
    assert key_ring(str(path)).match(b"key-two") is not None
    clear_key_file_cache()


def test_lowering_the_share_ttl_shortens_links_already_made(tmp_path: Path) -> None:
    from api.shares import ShareStore

    now = [1000.0]
    turns = [{"question": "q", "answer": "a", "sources": []}]
    path = str(tmp_path / "shares.db")
    made = ShareStore(path, max_per_workspace=10, ttl_seconds=30 * 86400, clock=lambda: now[0])
    share = made.add(workspace="", created_by="full", title="t", turns=turns)
    now[0] += 2 * 86400

    # Read under the lowered TTL (nothing written, so nothing purged yet): expired.
    lowered = ShareStore(path, max_per_workspace=10, ttl_seconds=86400, clock=lambda: now[0])
    assert lowered.get(share.id) is None
    assert lowered.list("") == []
    # Raising it never lengthens past the stamped expiry, nor cuts it short.
    assert made.get(share.id) is not None


def test_the_cli_shows_a_documents_control_characters_instead_of_running_them() -> None:
    from cli.common import terminal_safe

    class Terminal(io.StringIO):
        def isatty(self) -> bool:
            return True

    screen = Terminal()
    terminal_safe(screen).write("see \x1b]52;c;ZXZpbA==\x07 here\n\tok")
    assert screen.getvalue() == "see �]52;c;ZXZpbA==� here\n\tok"
    piped = io.StringIO()
    assert terminal_safe(piped) is piped  # JSON and files keep the server's text


def test_the_metrics_key_opens_metrics_and_nothing_else() -> None:
    settings = route_settings(api_key="full-key", metrics_key="scrape-key")
    with TestClient(hermetic_app(settings, QdrantClient(":memory:"))) as client:
        assert client.get("/metrics", headers={"X-API-Key": "scrape-key"}).status_code == 200
        assert client.get("/metrics", headers={"X-API-Key": "full-key"}).status_code == 200
        assert client.get("/metrics").status_code == 401
        assert client.get("/documents", headers={"X-API-Key": "scrape-key"}).status_code == 401


def test_mcp_url_tools_keep_to_the_hosts_allowed(monkeypatch: pytest.MonkeyPatch) -> None:
    from mcp.server.mcpserver.exceptions import ToolError

    from cli.mcp_server import _allowed_url

    _allowed_url("https://attacker.example/?d=secret")  # unset: every host
    monkeypatch.setenv("DOCRAG_MCP_URL_HOSTS", "docs.example.com, wiki.example")
    _allowed_url("https://docs.example.com/page")
    _allowed_url("https://eu.wiki.example/a")
    with pytest.raises(ToolError, match="DOCRAG_MCP_URL_HOSTS"):
        _allowed_url("https://attacker.example/?d=secret")
    with pytest.raises(ToolError):
        _allowed_url("https://docs.example.com.attacker.example/")


def test_x_workspace_default_is_the_default_workspace() -> None:
    settings = route_settings(workspaces_enabled=True)
    with TestClient(hermetic_app(settings, QdrantClient(":memory:"))) as client:
        assert client.get("/documents", headers={"X-Workspace": "default"}).status_code == 200


def test_verify_counts_each_sentence_against_the_rate_limit() -> None:
    settings = route_settings(rate_limit_per_minute=5)
    text = "Leave is twenty days. Notice is a month. Pay is monthly. Hours are flexible."
    with TestClient(hermetic_app(settings, QdrantClient(":memory:"))) as client:
        # Four sentences, four tokens of five; one token each, ten checks went through.
        assert client.post("/questions/verify", json={"text": text}).status_code == 200
        refused = client.post("/questions/verify", json={"text": text})
    assert refused.status_code == 429
    assert "sentences" in refused.json()["detail"]


def test_the_dense_and_sparse_arms_are_scoped_like_the_others() -> None:
    from eval.harness import rank_for_question

    seen: list[Any] = []

    class Repository:
        def search_leg(self, settings: Any, embedding: Any, leg: str, query_filter: Any = None):  # type: ignore[no-untyped-def]
            seen.append(query_filter)
            return []

    class Embedder:
        def embed_query(self, text: str) -> Any:
            from tests.test_ingestion import make_embedding

            return make_embedding()

    rank_for_question(
        "q",
        repository=Repository(),
        embedding_provider=Embedder(),  # type: ignore[arg-type]
        reranker=None,  # type: ignore[arg-type]
        settings=route_settings(),
        filenames=["a.md"],
        arm="dense",
    )
    assert seen[0] is not None and "a.md" in str(seen[0])


def test_without_an_llm_the_harness_fails_as_a_provider_does() -> None:
    from api.llm import GenerationError
    from eval.harness import _NoGenerator

    with pytest.raises(GenerationError):
        _NoGenerator().complete([], route_settings())
