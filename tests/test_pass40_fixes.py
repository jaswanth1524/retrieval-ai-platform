"""Pass 40: fixes from a review of the whole codebase."""

from __future__ import annotations

import httpx


def test_the_cli_waits_out_a_sane_retry_after_only() -> None:
    from cli.client import MAX_RETRY_AFTER_SECONDS, _retry_after

    def waited(value: str) -> float:
        return _retry_after(httpx.Response(429, headers={"Retry-After": value}))

    assert waited("nan") == 5.0 and waited("inf") == 5.0
    assert waited("86400") == MAX_RETRY_AFTER_SECONDS
    assert waited("2") == 2.0
