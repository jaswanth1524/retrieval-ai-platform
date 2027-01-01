"""Names and addresses in a URL: dot segments, IPv6 hosts and names that can't be used."""

from __future__ import annotations

import httpx
import pytest

from api.llm import redact_url
from cli.__main__ import main
from cli.client import DocragClient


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


def test_one_unusable_name_does_not_stop_the_other_deletes(
    capsys: pytest.CaptureFixture[str],
) -> None:
    asked: list[str] = []

    def answer(request: httpx.Request) -> httpx.Response:
        asked.append(request.url.path)
        return httpx.Response(200, json={})

    client = DocragClient("http://test", transport=httpx.MockTransport(answer))
    assert main(["delete", "bad\udcff.md", "good.md"], client=client) == 1
    assert asked == ["/documents/good.md"]
    assert "not valid UTF-8" in capsys.readouterr().err


def test_an_ipv6_address_keeps_its_brackets_without_the_password() -> None:
    assert redact_url("http://me:secret@[::1]:11434/v1") == "http://[::1]:11434/v1"
    assert redact_url("http://me:secret@host:1/x") == "http://host:1/x"
