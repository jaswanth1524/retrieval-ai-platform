"""Pass 38: CLI/MCP path segments, the follow-up search's slot, the scrape during a
lockout, METRICS_KEY, same-site exports, backup labels and webhooks, imports that
lose the queue race, the batch self-check, the answer cache's counts, manual
refresh checks."""

from __future__ import annotations

import httpx
import pytest


def test_a_dot_segment_never_reaches_another_route() -> None:
    from cli.client import DocragClient, DocragError

    sent: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        sent.append(request.url.raw_path.decode())
        return httpx.Response(204)

    client = DocragClient("http://127.0.0.1:8000", transport=httpx.MockTransport(handler))
    for name in ("../backups/backup-1.zip", "a/../../shares/x", "./a.md", "a//b.md", ".."):
        with pytest.raises(DocragError):
            client.delete(name)
    with pytest.raises(DocragError):
        client.delete_share("..")
    assert sent == []
    client.delete("reports/2024/q1 .pdf")
    assert sent == ["/documents/reports/2024/q1%20.pdf"]


def test_a_dns_name_starting_with_127_is_not_loopback(
    capsys: pytest.CaptureFixture[str],
) -> None:
    from cli import client as cli_client

    cli_client._warned_plain_http.clear()
    cli_client._warn_if_plain_http("http://127.0.0.1:8000")
    cli_client._warn_if_plain_http("http://[::1]:8000")
    assert capsys.readouterr().err == ""
    cli_client._warn_if_plain_http("http://127.docs.example.com")
    assert "unencrypted" in capsys.readouterr().err
