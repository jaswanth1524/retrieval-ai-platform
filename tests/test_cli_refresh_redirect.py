"""``docrag refresh`` on a document whose address now leads to another page."""

from __future__ import annotations

import io
import json

import httpx
import pytest

from cli.__main__ import main
from cli.client import DocragClient


class Server:
    def __init__(self) -> None:
        self.sent: list[object] = []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content) if request.content else None
        self.sent.append(body)
        if body == {"accept_redirect": True}:
            return httpx.Response(200, json={"filename": "a.html", "unchanged": True})
        said = "The address of 'a.html' now leads to another page: https://login.example/x."
        return httpx.Response(
            409, json={"detail": said, "redirected_to": "https://login.example/x"}
        )


def _run(server: Server, *args: str) -> tuple[int, str]:
    out = io.StringIO()
    http = httpx.Client(transport=httpx.MockTransport(server), base_url="http://server")
    client = DocragClient("http://server", http=http)
    return main([*args], client=client, out=out), out.getvalue()


def test_the_new_address_is_said_and_taken_only_with_the_flag(
    capsys: pytest.CaptureFixture[str],
) -> None:
    server = Server()
    code, _ = _run(server, "refresh", "a.html")
    assert code == 1 and "https://login.example/x" in capsys.readouterr().err
    code, _ = _run(server, "refresh", "a.html", "--accept-redirect")
    assert code == 0
    assert server.sent == [None, {"accept_redirect": True}]


def test_it_does_not_go_with_setting_the_interval() -> None:
    with pytest.raises(SystemExit) as refused:
        _run(Server(), "refresh", "a.html", "--accept-redirect", "--every", "never")
    assert refused.value.code == 2
