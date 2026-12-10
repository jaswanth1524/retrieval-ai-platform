"""Pass 37, the low findings: key-file revocation, share TTL, terminal escapes, the
metrics key, MCP URL hosts, the manifest cap, readiness caching, bulk re-index, URL
refresh of identical bytes, ``X-Workspace: default``, verify's rate charge, the eval
arms, the robots fallback and the stream error's status."""

from __future__ import annotations

import dataclasses
import gzip
import hashlib
import io
import os
import zipfile
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from qdrant_client import QdrantClient

from api.dependencies import clear_dependency_caches, get_qdrant_reachability_checker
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


def test_migrate_verify_refuses_a_manifest_past_the_cap(monkeypatch: pytest.MonkeyPatch) -> None:
    import cli.admin_commands as admin

    monkeypatch.setattr(admin, "_MANIFEST_MAX_BYTES", 16)
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as bundle:
        bundle.writestr("manifest.json", "{" + " " * 1000 + "}")
    with zipfile.ZipFile(buffer) as bundle, pytest.raises(ValueError, match="over"):
        admin._capped_member(bundle, "manifest.json")


def test_readiness_is_answered_from_a_moment_ago(monkeypatch: pytest.MonkeyPatch) -> None:
    import api.routes.ops

    monkeypatch.setattr(api.routes.ops, "READINESS_CACHE_SECONDS", 60.0)
    calls = []

    def reachable(_: QdrantClient) -> bool:
        calls.append(1)
        return True

    app = hermetic_app(route_settings(), QdrantClient(":memory:"))
    app.dependency_overrides[get_qdrant_reachability_checker] = lambda: reachable
    with TestClient(app) as client:
        first = client.get("/health/ready")
        second = client.get("/health/ready")
    assert first.json() == second.json()
    assert len(calls) == 1


def test_bulk_reindex_admits_a_document_alone(monkeypatch: pytest.MonkeyPatch) -> None:
    from fastapi import HTTPException

    import api.document_ops as ops
    from api.repository import DocumentMetadata

    asked: list[dict[str, Any]] = []

    class Queue:
        def enqueue(self, **kwargs: Any) -> Any:
            asked.append(kwargs)
            raise HTTPException(status_code=409, detail="busy")

    class Store:
        def identity(self, name: str) -> Any:
            return None

        def size(self, name: str) -> int:
            return 1

        def read(self, name: str) -> bytes:
            return b"x"

    class Repository:
        def ensure_writable(self, settings: Any) -> None:
            pass

        def filename_metadata(self, settings: Any) -> dict[str, DocumentMetadata]:
            return {"a.md": DocumentMetadata(1, 1, 1, None, incomplete=True)}

    monkeypatch.setattr(ops, "staleness", lambda settings, counter: lambda meta: False)
    monkeypatch.setattr(ops, "indexing_now", lambda settings: set())
    monkeypatch.setattr(ops, "read_within_backlog", lambda queue, size, read: read())
    monkeypatch.setattr(ops, "original_still_stored", lambda store, name, identity: None)
    outcome = ops.reindex_stale(Repository(), route_settings(), Queue(), Store(), None)  # type: ignore[arg-type]
    assert asked[0]["alone"] is True
    # Taken by a job admitted meanwhile: in progress, not failed.
    assert outcome.in_progress == ["a.md"] and outcome.failed == []


def test_a_refresh_that_downloads_the_bytes_indexed_queues_nothing() -> None:
    from api.repository import DocumentMetadata
    from api.url_fetch import FetchedDocument
    from api.url_refresh import _same_as_indexed

    content = b"same page"
    from api.documents import CHUNKER_VERSION

    meta = DocumentMetadata(
        1,
        1,
        len(content),
        None,
        chunker_version=CHUNKER_VERSION,
        content_sha256=hashlib.sha256(content).hexdigest(),
    )
    fetched = FetchedDocument("a.html", content, "https://example.com/a")
    assert _same_as_indexed(fetched, meta)
    assert not _same_as_indexed(FetchedDocument("a.html", b"new", "https://example.com/a"), meta)
    # New validators still go through a job, which stores them.
    with_etag = FetchedDocument("a.html", content, "https://example.com/a", etag='"v2"')
    assert not _same_as_indexed(with_etag, meta)
    # Under an older chunker the job re-indexes it.
    assert not _same_as_indexed(fetched, dataclasses.replace(meta, chunker_version=1))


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


def test_the_robots_fallback_reads_a_gzipped_robots_txt() -> None:
    from api.sitemap import read_sitemap
    from api.url_fetch import FetchedDocument

    robots = gzip.compress(b"Sitemap: https://example.com/s.xml\n")
    sitemap = (
        b'<?xml version="1.0"?><urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">'
        b"<url><loc>https://example.com/p</loc></url></urlset>"
    )
    pages = {
        "https://example.com/": b"<html>not a sitemap</html>",
        "https://example.com/robots.txt": robots,
        "https://example.com/s.xml": sitemap,
    }
    found = read_sitemap(
        "https://example.com/",
        lambda url: FetchedDocument("x", pages[url], url),
        same_host=True,
        limit=10,
    )
    assert "https://example.com/p" in str(found)


def test_a_stream_error_carries_the_status_a_response_would_have() -> None:
    from api.routes.questions import stream_error_status
    from api.tracing import TraceNotFoundError

    assert stream_error_status(TraceNotFoundError("gone")) == 404
    assert stream_error_status(RuntimeError("boom")) is None
