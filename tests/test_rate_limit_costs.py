"""What counts against the rate limit, how much, and for whom."""

from __future__ import annotations

from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from qdrant_client import QdrantClient

from api.rate_limit import client_bucket
from tests.helpers.keys import keys_with_a_rate
from tests.routes_http.support import hermetic_app, keyed_client
from tests.routes_http.support import make_settings as route_settings


def test_a_backup_download_counts_against_the_rate_limit() -> None:
    from api.request_guard import is_rate_limited

    assert is_rate_limited("GET", "/backups/docrag-20260101-000000.zip")
    assert not is_rate_limited("GET", "/backups")


def test_a_background_bundle_download_counts_against_the_rate_limit() -> None:
    from api.request_guard import is_rate_limited

    assert is_rate_limited("GET", "/admin/migrate/export/abc123")
    assert not is_rate_limited("GET", "/admin/migrate/exports")


@pytest.mark.parametrize(
    ("address", "bucket"),
    [
        ("203.0.113.9", "203.0.113.9"),
        ("2001:db8:1:2:aaaa::1", "2001:db8:1:2::/64"),
        ("2001:db8:1:2:bbbb::2", "2001:db8:1:2::/64"),
        ("::ffff:203.0.113.9", "203.0.113.9"),
        ("unknown", "unknown"),
    ],
)
def test_ipv6_clients_share_a_bucket_per_64(address: str, bucket: str) -> None:
    assert client_bucket(address) == bucket


def test_a_named_key_has_its_own_bucket_and_may_have_its_own_rate(tmp_path: Path) -> None:
    with keyed_client(
        "shared", api_keys_file=keys_with_a_rate(tmp_path), rate_limit_per_minute=3
    ) as client:

        def post(key: str) -> int:
            return client.post(
                "/search", json={"query": "q"}, headers={"X-API-Key": key}
            ).status_code

        assert [post("bob-key") for _ in range(3)][-1] == 429
        # Same address, another key: its own bucket, at the server's rate.
        assert [post("dana-key") == 429 for _ in range(4)] == [False, False, False, True]
        assert post("shared") != 429


def test_a_keys_own_rate_applies_with_the_server_limit_off(tmp_path: Path) -> None:
    with keyed_client("shared", api_keys_file=keys_with_a_rate(tmp_path)) as client:
        codes = [
            client.post(
                "/search", json={"query": "q"}, headers={"X-API-Key": "bob-key"}
            ).status_code
            for _ in range(3)
        ]
        assert codes[-1] == 429


def test_a_rate_limit_counts_each_question_of_a_batch() -> None:
    # One token per request let a 20-question batch cost what one question does.
    from tests.routes_http.support import keyed_client

    with keyed_client("", rate_limit_per_minute=4) as client:
        # Three questions: three of the four tokens.
        assert (
            client.post("/questions/batch", json={"questions": ["a?", "b?", "c?"]}).status_code
            == 200
        )
        refused = client.post("/questions/batch", json={"questions": ["d?", "e?"]})
        assert refused.status_code == 429
        assert int(refused.headers["retry-after"]) >= 1
        assert "each of its questions" in refused.json()["detail"]


def test_a_batch_bigger_than_the_rate_limit_still_goes_on_a_full_bucket() -> None:
    # Its own token taken by the guard, a batch past the limit could never be charged.
    from tests.routes_http.support import keyed_client

    with keyed_client("", rate_limit_per_minute=4) as client:
        batch = {"questions": [f"q{n}?" for n in range(10)]}
        assert client.post("/questions/batch", json=batch).status_code == 200
        refused = client.post("/questions/batch", json={"questions": ["a?", "b?"]})
        assert refused.status_code == 429


def test_a_cost_past_the_bucket_takes_the_whole_bucket() -> None:
    from api.rate_limit import RateLimiter

    now = [0.0]
    limiter = RateLimiter(4, clock=lambda: now[0])
    assert limiter.take("c", cost=10) == 0.0  # a full bucket: allowed, emptied
    assert limiter.take("c") > 0
    now[0] += 60.0
    assert limiter.take("c", cost=3) == 0.0
    assert limiter.take("c", cost=2) > 0


@pytest.mark.usefixtures("fresh_caches")
def test_verify_counts_each_sentence_against_the_rate_limit() -> None:
    settings = route_settings(rate_limit_per_minute=5)
    text = "Leave is twenty days. Notice is a month. Pay is monthly. Hours are flexible."
    with TestClient(hermetic_app(settings, QdrantClient(":memory:"))) as client:
        # Four sentences, four tokens of five; one token each, ten checks went through.
        assert client.post("/questions/verify", json={"text": text}).status_code == 200
        refused = client.post("/questions/verify", json={"text": text})
    assert refused.status_code == 429
    assert "sentences" in refused.json()["detail"]
