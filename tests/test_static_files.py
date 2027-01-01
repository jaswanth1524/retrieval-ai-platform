"""The UI's files as the API serves them."""

from __future__ import annotations

import gzip
from pathlib import Path

from fastapi import FastAPI
from fastapi.testclient import TestClient

from api.static_files import FrontendFiles


def test_a_compressed_page_is_revalidated_with_its_own_etag(tmp_path: Path) -> None:
    # The browser sends back the ETag it was given, the gzip copy's: it never matched the
    # original's, so index.html was downloaded again on every visit.
    page = b"<html>" + b"x" * 2000 + b"</html>"
    (tmp_path / "index.html").write_bytes(page)
    (tmp_path / "index.html.gz").write_bytes(gzip.compress(page))
    app = FastAPI()
    app.mount("/", FrontendFiles(directory=str(tmp_path), html=True))
    client = TestClient(app)

    first = client.get("/index.html", headers={"accept-encoding": "gzip"})
    assert first.status_code == 200 and first.headers["content-encoding"] == "gzip"
    again = client.get(
        "/index.html",
        headers={"accept-encoding": "gzip", "if-none-match": first.headers["etag"]},
    )
    assert again.status_code == 304
    assert again.headers["cache-control"] == "no-cache"
    assert again.headers["vary"] == "Accept-Encoding"
    # An outdated copy still gets the page.
    stale = client.get("/index.html", headers={"accept-encoding": "gzip", "if-none-match": '"x"'})
    assert stale.status_code == 200 and stale.headers["content-encoding"] == "gzip"
