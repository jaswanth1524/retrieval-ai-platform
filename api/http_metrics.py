"""Requests counted and timed by route (``docrag_http_request_seconds``).

The label is the route's template (``/documents/{filename:path}/outline``), never the
path asked for: paths carry document names, which would leak into the metrics and give
them no bound. A request no route matched (a 404, or one the guard refused before
routing) is ``unmatched``. The time is to the start of the response: a streamed
answer's length is the stage histograms' business.
"""

from __future__ import annotations

import time

from starlette.types import ASGIApp, Message, Receive, Scope, Send

from api.metrics import http_request_seconds

_METHODS = frozenset({"GET", "HEAD", "POST", "PUT", "PATCH", "DELETE", "OPTIONS"})
UNMATCHED = "unmatched"


class HttpMetricsMiddleware:
    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        started = time.monotonic()
        recorded = False

        def record(status: int) -> None:
            nonlocal recorded
            if recorded:
                return
            recorded = True
            method = str(scope.get("method", ""))
            # The router leaves the matched route on the scope.
            route = getattr(scope.get("route"), "path", "") or UNMATCHED
            http_request_seconds.labels(
                method=method if method in _METHODS else "OTHER",
                route=route,
                status=f"{status // 100}xx",
            ).observe(time.monotonic() - started)

        async def measured(message: Message) -> None:
            if message["type"] == "http.response.start":
                record(int(message.get("status", 0)))
            await send(message)

        try:
            await self.app(scope, receive, measured)
        except Exception:
            record(500)
            raise
