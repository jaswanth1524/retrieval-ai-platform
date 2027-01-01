"""Pass 20: features."""

from __future__ import annotations

from typing import Any

import pytest
from qdrant_client import QdrantClient


def test_a_background_import_says_how_it_ended(monkeypatch: pytest.MonkeyPatch) -> None:
    import threading

    import api.imports as imports

    sent: list[tuple[str, str]] = []
    monkeypatch.setattr(imports, "notify", lambda event, text: sent.append((event, text)))
    done = threading.Event()

    def run(status: Any) -> None:
        status.queued = 3

    def failing(status: Any) -> None:
        status.failed = 1
        status.note("b.txt: not a document")

    imports.start("archive", "docs.zip", "", "c", run, cleanup=done.set)
    assert done.wait(5)
    imports.start("archive", "bad.zip", "legal", "c", failing)
    for _ in range(100):
        if len(sent) == 2:
            break
        threading.Event().wait(0.05)
    assert sent[0][0] == "import_finished" and "3 queued" in sent[0][1]
    assert sent[1][0] == "import_failed" and "workspace 'legal'" in sent[1][1]
    assert "b.txt: not a document" in sent[1][1]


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
