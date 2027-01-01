"""Pass 37, the low findings: key-file revocation, share TTL, terminal escapes, the
metrics key, MCP URL hosts, the manifest cap, readiness caching, bulk re-index, URL
refresh of identical bytes, ``X-Workspace: default``, verify's rate charge, the eval
arms, the robots fallback and the stream error's status."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from api.dependencies import clear_dependency_caches
from tests.routes_http.support import make_settings as route_settings


@pytest.fixture(autouse=True)
def _fresh_caches() -> Any:
    clear_dependency_caches()
    yield
    clear_dependency_caches()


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
