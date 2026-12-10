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


def _stored_refresh_minutes(client: QdrantClient, collection: str) -> set[object]:
    records, _ = client.scroll(collection_name=collection, with_payload=True, limit=100)
    return {(record.payload or {}).get("source_refresh_minutes") for record in records}


def _ingest(repository, settings, refresh: int | None, carry: bool, text: str) -> None:  # type: ignore[no-untyped-def]
    from api.ingestion import ingest_chunks

    chunk = replace(
        make_chunk(text=text),
        source_url="https://example.com/a",
        source_refresh_minutes=refresh,
    )
    ingest_chunks(
        repository,
        settings,
        [chunk],
        FakeEmbeddingProvider([make_embedding()]),
        carry_tags=True,
        carry_refresh=carry,
    )


def test_a_refresh_in_flight_keeps_the_interval_stored_now() -> None:
    settings = make_settings()
    client = QdrantClient(":memory:")
    repository = VectorRepository(client)
    _ingest(repository, settings, 60, False, "first")
    # PATCH .../refresh-settings while a refresh that read 60 was fetching.
    repository.set_source_details(settings, "guide.md", None, None, 1440)

    _ingest(repository, settings, 60, True, "second")
    assert _stored_refresh_minutes(client, settings.qdrant_collection) == {1440}

    # A caller that sets the interval itself still sets it.
    _ingest(repository, settings, 30, False, "third")
    assert _stored_refresh_minutes(client, settings.qdrant_collection) == {30}


def test_a_carried_interval_from_another_url_is_not_taken() -> None:
    settings = make_settings()
    client = QdrantClient(":memory:")
    repository = VectorRepository(client)
    chunk = replace(make_chunk(), source_url="https://example.com/old", source_refresh_minutes=5)
    from api.ingestion import ingest_chunks

    ingest_chunks(repository, settings, [chunk], FakeEmbeddingProvider([make_embedding()]))

    _ingest(repository, settings, 60, True, "moved")
    assert _stored_refresh_minutes(client, settings.qdrant_collection) == {60}
