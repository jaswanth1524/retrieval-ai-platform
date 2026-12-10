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
