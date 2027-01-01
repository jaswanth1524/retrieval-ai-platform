"""Pass 37, the low findings: key-file revocation, share TTL, terminal escapes, the
metrics key, MCP URL hosts, the manifest cap, readiness caching, bulk re-index, URL
refresh of identical bytes, ``X-Workspace: default``, verify's rate charge, the eval
arms, the robots fallback and the stream error's status."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from api.dependencies import clear_dependency_caches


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
