"""A webhook that records what it is sent, and a notifier that posts to it."""

from __future__ import annotations

import threading
from typing import Any

import httpx

from api.notify import Notifier
from tests.factories import make_test_settings


class Webhook:
    def __init__(self, status: int = 200) -> None:
        self.status = status
        self.calls: list[dict[str, Any]] = []
        self.arrived = threading.Event()

    def __call__(self, url: str, **kwargs: Any) -> httpx.Response:
        self.calls.append({"url": url, **kwargs})
        self.arrived.set()
        return httpx.Response(self.status, request=httpx.Request("POST", url))


def notifier_for(webhook: Webhook, clock: list[float], **settings: object) -> Notifier:
    return Notifier(
        make_test_settings(notify_url="https://hooks.example.com/T0/secret", **settings),
        post=webhook,
        clock=lambda: clock[0],
        check_address=lambda url: None,
    )
