"""Uploads sent with "if absent" never replace a document."""

from __future__ import annotations

import pytest

from tests.helpers.servers import client_qdrant_settings
from tests.routes_http.support import upload_and_wait


def test_an_upload_with_if_absent_never_replaces(monkeypatch: pytest.MonkeyPatch) -> None:
    for client, _, _ in client_qdrant_settings(monkeypatch):
        assert upload_and_wait(client, "a.txt", b"Intro\nalpha")["state"] == "done"
        refused = client.post(
            "/documents", files={"file": ("a.txt", b"Intro\nbeta")}, data={"if_absent": "true"}
        )
        assert refused.status_code == 409 and "already indexed" in refused.json()["detail"]
        fresh = client.post(
            "/documents", files={"file": ("b.txt", b"Intro\nbeta")}, data={"if_absent": "true"}
        )
        assert fresh.status_code == 202
        # Without it an upload replaces, as always.
        again = client.post("/documents", files={"file": ("a.txt", b"Intro\ngamma")})
        assert again.status_code == 202


def test_if_absent_is_checked_where_the_job_is_admitted(monkeypatch: pytest.MonkeyPatch) -> None:
    import api.routes.documents_write as write_routes
    from api.ingestion import ingest_sequencer
    from api.workspaces import document_key

    for client, _, settings in client_qdrant_settings(monkeypatch):
        # The route's early check sees nothing (it ran before another upload of the
        # name was admitted): the admission must still refuse.
        monkeypatch.setattr(write_routes, "known_filenames", lambda repository, s: [])
        key = document_key(settings, "c.txt")
        ingest_sequencer.admit(key)
        try:
            racing = client.post(
                "/documents", files={"file": ("c.txt", b"Intro\nmine")}, data={"if_absent": "true"}
            )
            assert racing.status_code == 409, racing.text
        finally:
            ingest_sequencer.release(key)
        # Indexed meanwhile (the other upload finished): refused once admitted too.
        assert upload_and_wait(client, "c.txt", b"Intro\ntheirs")["state"] == "done"
        late = client.post(
            "/documents", files={"file": ("c.txt", b"Intro\nmine")}, data={"if_absent": "true"}
        )
        assert late.status_code == 409
        assert "c.txt" not in ingest_sequencer.in_flight()
        fresh = client.post(
            "/documents", files={"file": ("d.txt", b"Intro\nnew")}, data={"if_absent": "true"}
        )
        assert fresh.status_code == 202
