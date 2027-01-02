"""Request ids: one per HTTP request, on the response and in every log line it causes.

An incoming ``X-Request-ID`` (from a proxy or a client retrying) is kept when it is a
sane token; otherwise one is generated. It lives in a context variable for the
request's duration, which the SSE producer thread and ingest jobs copy, so a question
or an upload can be followed from the access log through retrieval to its trace.
"""

from __future__ import annotations

import contextvars
import logging
import re
import time
import uuid
from collections.abc import Callable
from concurrent.futures import Executor, Future
from contextvars import ContextVar

from starlette.responses import JSONResponse
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from api import otel

HEADER = "X-Request-ID"
_VALID = re.compile(r"^[A-Za-z0-9._-]{1,64}$")

request_id_var: ContextVar[str | None] = ContextVar("docrag_request_id", default=None)

# One record per request, emitted only under LOG_FORMAT=json (see api/logging_config.py),
# where it stands in for uvicorn's access line, which can't carry the request id.
access_logger = logging.getLogger("api.access")


def current_request_id() -> str | None:
    return request_id_var.get()


def submit_in_context[R](executor: Executor, function: Callable[[], R]) -> Future[R]:
    """``executor.submit(function)``, run in a copy of the caller's context.

    A pool thread starts with an empty context, so its log lines lost the request id.
    One copy per task: a single Context can't be entered by two threads at once.
    """

    return executor.submit(contextvars.copy_context().run, function)


class RequestIdMiddleware:
    """Outermost middleware: sets the request id before anything else runs."""

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        supplied = dict(scope.get("headers", [])).get(b"x-request-id", b"").decode("latin-1")
        request_id = supplied if _VALID.match(supplied) else uuid.uuid4().hex
        token = request_id_var.set(request_id)
        otel.note_request_id(request_id)

        started = time.monotonic()
        status = 0

        async def send_with_id(message: Message) -> None:
            nonlocal status
            if message["type"] == "http.response.start":
                status = int(message.get("status", 0))
                headers = [
                    (key, value)
                    for key, value in message.get("headers", [])
                    if key.lower() != b"x-request-id"
                ]
                headers.append((b"x-request-id", request_id.encode("latin-1")))
                message = {**message, "headers": headers}
            await send(message)

        failed = False
        try:
            await self.app(scope, receive, send_with_id)
        except Exception:
            # Starlette's own 500 is sent from outside this middleware, without the id the
            # person needs to find the error in the log.
            failed = True
            if status == 0:
                await JSONResponse(
                    {"detail": f"Unexpected server error (request id {request_id})."},
                    status_code=500,
                )(scope, receive, send_with_id)
            raise
        finally:
            if access_logger.isEnabledFor(logging.INFO):
                access_logger.info(
                    "%s %s %s",
                    scope.get("method", ""),
                    scope.get("path", ""),
                    status or "-",
                    extra={
                        "http": {
                            "method": scope.get("method", ""),
                            "path": scope.get("path", ""),
                            # 0: the response never started (the client left first).
                            "status": status,
                            "duration_ms": round((time.monotonic() - started) * 1000, 1),
                        }
                    },
                )
            if not failed:
                # Kept after a failure: the server logs the traceback once this returns,
                # on the same task, and that line needs the id most.
                request_id_var.reset(token)


class RequestIdFilter(logging.Filter):
    """Stamps ``record.request_id`` ("-" outside a request) for the log formats."""

    def filter(self, record: logging.LogRecord) -> bool:
        record.request_id = request_id_var.get() or "-"
        return True
