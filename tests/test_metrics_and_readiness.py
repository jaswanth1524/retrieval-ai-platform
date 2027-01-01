"""Metrics for requests, backups, storage and the index, and the readiness route."""

from __future__ import annotations

import logging

import pytest
from fastapi.testclient import TestClient
from qdrant_client import QdrantClient

from api.dependencies import get_qdrant_reachability_checker
from api.metrics import auth_failures_total, http_request_seconds
from tests.helpers.servers import server_and_qdrant
from tests.routes_http.support import hermetic_app, keyed_client, upload_and_wait
from tests.routes_http.support import make_settings as route_settings


def test_backup_and_storage_gauges_report_what_the_alerts_watch(tmp_path: object) -> None:
    import threading

    from prometheus_client import REGISTRY

    from api.metrics import watch_storage
    from api.scheduled_backup import BackupStatus, ScheduledBackup
    from tests.factories import make_test_settings

    loop = ScheduledBackup(
        make_test_settings(backup_dir=str(tmp_path)),
        None,
        lambda: [],
        None,
        threading.Lock(),  # type: ignore[arg-type]
    )
    loop._note(BackupStatus(at=1234.0, workspace="w1", ok=True))
    loop._note(BackupStatus(at=1300.0, workspace="w1", ok=False, error="disk"))
    assert REGISTRY.get_sample_value("docrag_backup_last_ok", {"workspace": "w1"}) == 0
    assert (
        REGISTRY.get_sample_value(
            "docrag_backup_last_success_timestamp_seconds", {"workspace": "w1"}
        )
        == 1234.0
    )
    watch_storage([("BACKUP_DIR", str(tmp_path))])
    free = REGISTRY.get_sample_value("docrag_storage_free_bytes", {"setting": "BACKUP_DIR"})
    assert free is not None and free > 0


def test_the_index_size_is_read_from_qdrant_and_exported(monkeypatch: pytest.MonkeyPatch) -> None:
    from api import metrics
    from api.repository import VectorRepository

    with server_and_qdrant(monkeypatch) as (client, qdrant):
        upload_and_wait(client, "a.txt", b"Intro\nalpha")
        from api.dependencies import get_app_settings

        size = VectorRepository(qdrant).index_size(get_app_settings())
        assert size is not None and size.points == 1 and size.vector_bytes > 0
        findings = client.get("/admin/doctor").json()["findings"]
        assert any(f["subject"] == "QDRANT" for f in findings)
    metrics.watch_index(lambda: (7, 700))
    assert metrics.index_points.collect()[0].samples[0].value == 7
    metrics.watch_index(lambda: None)


KEY = {"X-API-Key": "shared"}


def _requests(route: str, status: str, method: str = "GET") -> float:
    for metric in http_request_seconds.collect():
        for sample in metric.samples:
            if sample.name.endswith("_count") and sample.labels == {
                "method": method,
                "route": route,
                "status": status,
            }:
                return sample.value
    return 0.0


def _failures(reason: str) -> float:
    return auth_failures_total.labels(reason=reason)._value.get()


def test_requests_are_counted_by_route_template_never_by_path() -> None:
    before = _requests("/documents/{filename:path}/outline", "4xx")
    unmatched = _requests("unmatched", "4xx")
    with keyed_client("shared") as client:
        client.get("/documents/secret-plan.pdf/outline", headers=KEY)
        client.get("/no/such/route", headers=KEY)
    assert _requests("/documents/{filename:path}/outline", "4xx") == before + 1
    assert _requests("unmatched", "4xx") == unmatched + 1
    labels = {
        sample.labels.get("route", "")
        for metric in http_request_seconds.collect()
        for sample in metric.samples
    }
    assert not any("secret-plan" in label for label in labels)


def test_refused_keys_are_counted_and_logged_once_a_minute(
    caplog: pytest.LogCaptureFixture,
) -> None:
    before = {r: _failures(r) for r in ("missing", "invalid", "read_only")}
    with keyed_client("shared", api_read_key="reader") as client:
        with caplog.at_level(logging.WARNING, logger="api.request_guard"):
            assert client.get("/documents").status_code == 401
            for _ in range(3):
                assert client.get("/documents", headers={"X-API-Key": "no"}).status_code == 401
            assert client.get("/export", headers={"X-API-Key": "reader"}).status_code == 403
    assert _failures("missing") == before["missing"] + 1
    assert _failures("invalid") == before["invalid"] + 3
    assert _failures("read_only") == before["read_only"] + 1
    warned = [r for r in caplog.records if "refused" in r.getMessage()]
    assert len(warned) == 1


@pytest.mark.usefixtures("fresh_caches")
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
