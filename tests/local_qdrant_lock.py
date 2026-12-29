"""qdrant-client's in-process collections, one call at a time.

``QdrantClient(":memory:")`` isn't thread-safe: an upload read the collection while
another one was adding its first points, and failed with an ``IndexError`` ("unexpected
server error"). A Qdrant server handles that itself, so only the tests' stand-in needs
the lock. It showed when the suite ran on several processes; a busy machine is enough.
"""

from __future__ import annotations

import functools
import inspect
import threading
from collections.abc import Callable
from typing import Any

from qdrant_client.local.local_collection import LocalCollection

_LOCK = "_test_lock"


def _one_at_a_time(method: Callable[..., Any]) -> Callable[..., Any]:
    @functools.wraps(method)
    def locked(self: LocalCollection, *args: Any, **kwargs: Any) -> Any:
        with getattr(self, _LOCK):
            return method(self, *args, **kwargs)

    return locked


def install() -> None:
    """Give every in-process collection its own lock, held by each of its public calls."""

    if hasattr(LocalCollection.__init__, "__wrapped__"):
        return
    for name, method in list(vars(LocalCollection).items()):
        if inspect.isfunction(method) and not name.startswith("_"):
            setattr(LocalCollection, name, _one_at_a_time(method))
    create = LocalCollection.__init__

    @functools.wraps(create)
    def created(self: LocalCollection, *args: Any, **kwargs: Any) -> None:
        setattr(self, _LOCK, threading.RLock())  # one public call makes others
        create(self, *args, **kwargs)

    LocalCollection.__init__ = created
