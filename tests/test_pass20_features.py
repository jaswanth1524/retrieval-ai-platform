"""Pass 20: features."""

from __future__ import annotations

from qdrant_client import QdrantClient


def test_wrong_keys_are_limited_even_with_the_rate_limit_off() -> None:
    from fastapi.testclient import TestClient

    from api.dependencies import clear_dependency_caches
    from tests.routes_http.support import hermetic_app
    from tests.routes_http.support import make_settings as route_settings

    clear_dependency_caches()
    settings = route_settings(api_key="right-key", failed_key_attempts_per_minute=3)
    with TestClient(hermetic_app(settings, QdrantClient(":memory:"))) as client:
        codes = [
            client.get("/documents", headers={"X-API-Key": "guess"}).status_code for _ in range(5)
        ]
        assert codes == [401, 401, 401, 429, 429]
        # Pass 37: past the limit no key is checked, the right one included, or the
        # limit only changed the status code of a wrong guess.
        assert client.get("/documents", headers={"X-API-Key": "right-key"}).status_code == 429
    clear_dependency_caches()
