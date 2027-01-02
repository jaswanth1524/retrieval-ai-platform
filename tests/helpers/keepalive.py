"""``api.sse.with_keepalive_async`` read one item at a time by a test without a loop."""

from __future__ import annotations

import asyncio
from collections.abc import Generator, Iterator
from typing import Any

from api.sse import with_keepalive_async


def with_keepalive[T](source: Iterator[T], interval: float, **hooks: Any) -> Generator[T | None]:
    loop = asyncio.new_event_loop()
    items = with_keepalive_async(source, interval, **hooks)
    try:
        while True:
            try:
                item = loop.run_until_complete(anext(items))
            except StopAsyncIteration:
                return
            yield item
    finally:
        loop.run_until_complete(items.aclose())
        loop.close()
