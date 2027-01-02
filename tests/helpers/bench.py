"""A question stream whose server answers from memory."""

from __future__ import annotations

import json
from typing import Any

import httpx


def stream_transport(seen: list[dict[str, Any]]) -> httpx.MockTransport:
    def handler(request: httpx.Request) -> httpx.Response:
        seen.append({"headers": dict(request.headers), "body": json.loads(request.content)})
        frames = [
            {"type": "delta", "text": "Hi"},
            {"type": "done", "timings": {"rerank_ms": 100 + len(seen), "total_ms": 300}},
        ]
        body = "".join(f"data: {json.dumps(frame)}\n\n" for frame in frames)
        return httpx.Response(200, text=body)

    return httpx.MockTransport(handler)
