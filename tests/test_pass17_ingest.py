"""Pass 17: ingest and ops fixes."""

from __future__ import annotations

import httpx
import pytest


def test_the_cli_preview_raises_a_docrag_error_for_an_error_response(tmp_path: object) -> None:
    from pathlib import Path

    from cli.client import DocragClient, DocragError

    file = Path(str(tmp_path)) / "notes.xyz"
    file.write_bytes(b"x")
    http = httpx.Client(
        base_url="http://docrag.test",
        transport=httpx.MockTransport(
            lambda request: httpx.Response(400, json={"detail": "Unsupported file type."})
        ),
    )
    with pytest.raises(DocragError, match="Unsupported"):
        DocragClient("http://docrag.test", http=http).preview(file)
