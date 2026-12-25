"""A test's app is freed once the test is over (see tests/conftest.py)."""

from __future__ import annotations

import gc
import weakref

from fastapi.testclient import TestClient

from api.main import create_app
from tests.conftest import FASTAPI_CALL_CACHES


def _used_app() -> weakref.ref[object]:
    app = create_app()
    with TestClient(app) as client:
        assert client.get("/health").status_code == 200
        client.get("/documents/jobs/none")
    return weakref.ref(app)


def test_nothing_keeps_a_finished_tests_app_alive() -> None:
    app = _used_app()
    for cached in FASTAPI_CALL_CACHES:  # as the fixture does after each test
        cached.cache_clear()
    gc.collect()
    assert app() is None
