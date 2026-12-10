"""Pass 37: the wrong-key limit holds back the right key too, and a refresh or re-index
in flight keeps a refresh interval changed meanwhile."""

from __future__ import annotations

from dataclasses import replace

from qdrant_client import QdrantClient

from api.rate_limit import RateLimiter
from api.repository import VectorRepository
from tests.test_ingestion import FakeEmbeddingProvider, make_chunk, make_embedding, make_settings


class Clock:
    def __init__(self) -> None:
        self.now = 0.0

    def __call__(self) -> float:
        return self.now


def test_a_client_past_the_wrong_key_limit_gets_no_key_checked() -> None:
    from fastapi.testclient import TestClient

    from api.dependencies import clear_dependency_caches
    from tests.routes_http.support import hermetic_app
    from tests.routes_http.support import make_settings as route_settings

    clear_dependency_caches()
    settings = route_settings(api_key="right-key", failed_key_attempts_per_minute=2)
    with TestClient(hermetic_app(settings, QdrantClient(":memory:"))) as client:
        # Below the limit the right key works between guesses.
        assert client.get("/documents", headers={"X-API-Key": "guess"}).status_code == 401
        assert client.get("/documents", headers={"X-API-Key": "right-key"}).status_code == 200
        assert client.get("/documents", headers={"X-API-Key": "guess"}).status_code == 401
        # Spent: the right key is refused unchecked, so guessing can't go on at full
        # speed with only the status code of a wrong guess changed.
        refused = client.get("/documents", headers={"X-API-Key": "right-key"})
        assert refused.status_code == 429
        assert int(refused.headers["Retry-After"]) >= 1
    clear_dependency_caches()


def test_wait_for_spends_nothing() -> None:
    clock = Clock()
    limiter = RateLimiter(2, clock=clock)
    assert limiter.wait_for("a") == 0.0
    limiter.take("a")
    limiter.take("a")
    assert limiter.wait_for("a") > 0
    clock.now = 30.0
    assert limiter.wait_for("a") == 0.0
    assert limiter.wait_for("a") == 0.0  # still a token: looking took none


def test_an_emptied_bucket_is_not_forgotten_before_a_full_one() -> None:
    clock = Clock()
    limiter = RateLimiter(2, max_clients=2, clock=clock)
    limiter.take("guesser")
    limiter.take("guesser")  # empty
    limiter.take("other")  # one token left
    limiter.take("newcomer")  # over the cap: "other" goes, not the older "guesser"

    assert limiter.wait_for("guesser") > 0
