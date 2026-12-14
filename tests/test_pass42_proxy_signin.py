"""Pass 42: sign-in through a reverse proxy (TRUSTED_HEADER_USER)."""

from __future__ import annotations

from collections.abc import Generator
from typing import Any

import pytest
from fastapi.testclient import TestClient
from pydantic import ValidationError
from qdrant_client import QdrantClient

import api.request_guard
from api.dependencies import clear_dependency_caches
from tests.routes_http.support import hermetic_app, make_settings

SECRET = "s" * 40
SIGNED_IN = {"Remote-User": "alice", "X-DocRAG-Proxy-Secret": SECRET}


def _client(monkeypatch: pytest.MonkeyPatch, **settings: Any) -> Generator[TestClient]:
    clear_dependency_caches()
    config = make_settings(
        api_key="k" * 32,
        trusted_header_user="Remote-User",
        trusted_header_secret=SECRET,
        **settings,
    )
    monkeypatch.setattr("api.main.get_app_settings", lambda: config)
    monkeypatch.setattr("api.dependencies.get_app_settings", lambda: config)
    monkeypatch.setattr("api.request_guard.get_app_settings", lambda: config, raising=False)
    with TestClient(hermetic_app(config, QdrantClient(":memory:"))) as client:
        yield client
    monkeypatch.undo()
    clear_dependency_caches()


@pytest.fixture
def reader(monkeypatch: pytest.MonkeyPatch) -> Generator[TestClient]:
    yield from _client(monkeypatch)


@pytest.fixture
def writer(monkeypatch: pytest.MonkeyPatch) -> Generator[TestClient]:
    yield from _client(monkeypatch, trusted_header_level="full")


def test_the_proxys_user_is_let_in_only_with_its_secret(
    reader: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    actors: list[tuple[str, ...]] = []
    original = api.request_guard.set_actor
    monkeypatch.setattr(
        api.request_guard,
        "set_actor",
        lambda *args: (actors.append(args), original(*args))[1],
    )
    assert reader.get("/documents", headers=SIGNED_IN).status_code == 200
    assert actors[-1][0] == "read" and actors[-1][2] == "user:alice"
    # The header alone is anyone's to send.
    assert reader.get("/documents", headers={"Remote-User": "alice"}).status_code == 401
    wrong = {**SIGNED_IN, "X-DocRAG-Proxy-Secret": "x" * 40}
    assert reader.get("/documents", headers=wrong).status_code == 401
    # A key sent with it is judged as a key.
    keyed = {**SIGNED_IN, "X-API-Key": "wrong"}
    assert reader.get("/documents", headers=keyed).status_code == 401


def test_a_signed_in_reader_may_not_change_the_corpus(reader: TestClient) -> None:
    assert reader.delete("/documents/a.md", headers=SIGNED_IN).status_code == 403


def test_a_signed_in_user_at_full_level_may(writer: TestClient) -> None:
    assert writer.delete("/documents/a.md", headers=SIGNED_IN).status_code == 404


def test_it_needs_a_long_secret_a_key_and_the_cross_site_guard() -> None:
    base: dict[str, Any] = {"trusted_header_user": "Remote-User", "api_key": "k" * 32}
    with pytest.raises(ValidationError, match="TRUSTED_HEADER_SECRET"):
        make_settings(**base, trusted_header_secret="short")
    with pytest.raises(ValidationError, match="API_KEY"):
        make_settings(**{**base, "api_key": ""}, trusted_header_secret=SECRET)
    with pytest.raises(ValidationError, match="CROSS_SITE_GUARD"):
        make_settings(**base, trusted_header_secret=SECRET, cross_site_guard=False)


def test_a_repeated_sign_in_header_is_refused(reader: TestClient) -> None:
    doubled = [
        ("Remote-User", "admin"),
        ("Remote-User", "alice"),
        ("X-DocRAG-Proxy-Secret", SECRET),
    ]
    assert reader.get("/documents", headers=doubled).status_code == 400
    two_secrets = [("Remote-User", "alice"), ("X-DocRAG-Proxy-Secret", SECRET)] * 1 + [
        ("X-DocRAG-Proxy-Secret", SECRET)
    ]
    assert reader.get("/documents", headers=two_secrets).status_code == 400


def test_one_client_guessing_keys_behind_the_proxy_does_not_lock_out_signed_in_users(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    for client in _client(monkeypatch, failed_key_attempts_per_minute=2):
        for _ in range(4):
            client.get("/documents", headers={"X-API-Key": "stale-key"})
        assert client.get("/documents", headers={"X-API-Key": "stale-key"}).status_code == 429
        assert client.get("/documents", headers=SIGNED_IN).status_code == 200


def test_a_missing_proxy_secret_is_its_own_refusal_reason(reader: TestClient) -> None:
    from api.metrics import auth_failures_total

    before = auth_failures_total.labels(reason="proxy_secret")._value.get()
    assert reader.get("/documents", headers={"Remote-User": "alice"}).status_code == 401
    assert auth_failures_total.labels(reason="proxy_secret")._value.get() == before + 1


def test_the_header_name_must_be_a_header_name() -> None:
    with pytest.raises(ValidationError, match="header name"):
        make_settings(
            api_key="k" * 32, trusted_header_user="Remote User", trusted_header_secret=SECRET
        )


def test_a_cancel_after_the_last_answer_leaves_the_job_done() -> None:
    from api.batch_jobs import BatchJob, run_batch_job

    job = BatchJob("j", "c", ["a", "b"])

    def answer(question: str, should_stop: Any) -> str:
        if question == "b":
            job.cancel.set()  # pressed as the last one finished
        return question.upper()

    run_batch_job(job, lambda: lambda: None, answer, lambda q, e: None, report=lambda _j: None)
    assert job.state == "done" and job.answers == ["A", "B"]
