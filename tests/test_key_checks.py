"""How a request's key is checked, and what a limited key may open."""

from __future__ import annotations

from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from qdrant_client import QdrantClient

import api.dependencies as dependencies
from api.keys import key_table
from tests.factories import make_test_settings
from tests.routes_http.support import hermetic_app, keyed_client, make_settings
from tests.routes_http.support import make_settings as route_settings


def test_shared_keys_are_compared_as_digests(monkeypatch: pytest.MonkeyPatch) -> None:
    # compare_digest on the raw keys can show their length by timing.
    lengths: list[tuple[int, int]] = []
    real = dependencies.secrets.compare_digest

    def watching(first: bytes, second: bytes) -> bool:
        lengths.append((len(first), len(second)))
        return real(first, second)

    monkeypatch.setattr(dependencies.secrets, "compare_digest", watching)
    settings = make_settings(api_key="a-long-full-key", api_read_key="read")
    grant = dependencies.key_grant(settings, b"a-long-full-key")
    assert grant is not None and grant.level == "full"
    grant = dependencies.key_grant(settings, b"read")
    assert grant is not None and grant.level == "read"
    assert dependencies.key_grant(settings, b"x") is None
    assert dependencies.key_grant(settings, "naïve".encode()) is None
    assert lengths and set(lengths) == {(32, 32)}


def test_one_request_is_judged_by_one_look_at_the_key(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # The keys file may change between the guard's check and the route's.
    keys = tmp_path / "keys.toml"
    keys.write_text(key_table("carol", "carol-key", "full", ["*"]))
    looked: list[bytes] = []
    real = dependencies.key_ring

    def watching(*args: object) -> object:
        ring = real(*args)  # type: ignore[arg-type]
        looked.append(b"x")
        return ring

    monkeypatch.setattr(dependencies, "key_ring", watching)
    with keyed_client("shared", api_keys_file=str(keys)) as client:
        headers = {"X-API-Key": "carol-key"}
        assert client.get("/documents", headers=headers).status_code == 200
        assert len(looked) == 1
        # The next request looks again: a removed key stops working.
        keys.write_text(key_table("dana", "dana-key", "full", ["*"]))
        assert client.get("/documents", headers=headers).status_code == 401


def test_docs_pages_can_be_turned_off(monkeypatch: pytest.MonkeyPatch) -> None:
    from fastapi.testclient import TestClient

    from api.dependencies import clear_dependency_caches
    from api.main import create_app

    monkeypatch.setenv("DOCS_ENABLED", "false")
    clear_dependency_caches()
    app = create_app()
    with TestClient(app) as client:
        assert client.get("/docs").status_code == 404
        assert client.get("/redoc").status_code == 404
    paths = {getattr(route, "path", "") for route in app.routes}
    assert "/openapi.json" in paths
    clear_dependency_caches()


@pytest.mark.usefixtures("fresh_caches")
def test_the_metrics_key_opens_metrics_and_nothing_else() -> None:
    settings = route_settings(api_key="full-key", metrics_key="scrape-key")
    with TestClient(hermetic_app(settings, QdrantClient(":memory:"))) as client:
        assert client.get("/metrics", headers={"X-API-Key": "scrape-key"}).status_code == 200
        assert client.get("/metrics", headers={"X-API-Key": "full-key"}).status_code == 200
        assert client.get("/metrics").status_code == 401
        assert client.get("/documents", headers={"X-API-Key": "scrape-key"}).status_code == 401


@pytest.mark.usefixtures("fresh_caches")
def test_x_workspace_default_is_the_default_workspace() -> None:
    settings = route_settings(workspaces_enabled=True)
    with TestClient(hermetic_app(settings, QdrantClient(":memory:"))) as client:
        assert client.get("/documents", headers={"X-Workspace": "default"}).status_code == 200


def test_metrics_key_must_differ_from_the_shared_keys() -> None:
    with pytest.raises(ValueError, match="METRICS_KEY must differ"):
        make_test_settings(api_key="same-key", metrics_key="same-key")
    with pytest.raises(ValueError, match="METRICS_KEY must differ"):
        make_test_settings(api_key="full", api_read_key="read", metrics_key="read")
