"""Pass 48: what a hunt after the compute changes found (each test fails on the code before)."""

from __future__ import annotations


def test_the_mcp_server_says_its_version() -> None:
    from api.version import app_version
    from cli.mcp_server import build_server

    assert build_server().version == app_version()
