"""The command line run in the test's own process."""

from __future__ import annotations

import io
from collections.abc import Callable

import httpx

from cli.__main__ import main
from cli.client import DocragClient


def run_cli(client: DocragClient, *argv: str) -> tuple[int, str]:
    out = io.StringIO()
    return main(list(argv), client=client, out=out), out.getvalue()


def scripted_client(handler: Callable[[httpx.Request], httpx.Response]) -> DocragClient:
    """A client whose server is ``handler``; its waits take no time."""

    return DocragClient(
        "http://srv", None, transport=httpx.MockTransport(handler), sleep=lambda _: None
    )
