"""One server process per data directory (PROCESS_LOCK_PATH).

The filename locks, question slots, rate limiters, job registry, caches and background
loops (scheduled backups, the watcher, URL refresh) live in one process's memory. A
second process on the same data (``--workers 2``, a scaled compose service, two replicas
on one volume) ran them all twice, silently. Startup now takes an exclusive lock on a
file and refuses when another process holds it.

An advisory ``flock``: it catches processes on one host (containers sharing a volume
included), not replicas on different machines over a network filesystem. The operating
system drops it when the process ends, however it ends, so nothing is left to clean up.
"""

from __future__ import annotations

import logging
import os
from pathlib import Path

try:
    import fcntl
except ImportError:  # pragma: no cover - not a Unix system
    fcntl = None  # type: ignore[assignment]

logger = logging.getLogger(__name__)


class AlreadyRunningError(RuntimeError):
    """Another server process holds the lock."""


class ProcessLock:
    def __init__(self, descriptor: int) -> None:
        self._descriptor: int | None = descriptor

    def release(self) -> None:
        if self._descriptor is not None:
            os.close(self._descriptor)  # closing drops the flock
            self._descriptor = None


def acquire_process_lock(path: str) -> ProcessLock | None:
    """The lock on ``path``; None without a path, or (logged) when the file can't be
    made or locked here — that never stops a server. Raises ``AlreadyRunningError``
    when another process holds it."""

    if not path.strip() or fcntl is None:
        return None
    try:
        Path(path).parent.mkdir(parents=True, exist_ok=True)
        descriptor = os.open(path, os.O_RDWR | os.O_CREAT, 0o600)
    except OSError as exc:
        logger.warning("No process lock: %s can't be opened (%s).", path, exc.strerror or exc)
        return None
    try:
        fcntl.flock(descriptor, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError as exc:
        os.close(descriptor)
        raise AlreadyRunningError(
            f"Another DocRAG process is using this data directory (it holds {path}). "
            "Run one server process: its locks, queues and background tasks aren't "
            "shared between processes (no --workers, one replica per data directory). "
            "A separate server needs its own data directory, or its own "
            "PROCESS_LOCK_PATH."
        ) from exc
    except OSError as exc:
        os.close(descriptor)
        logger.warning("No process lock: %s can't be locked (%s).", path, exc.strerror or exc)
        return None
    return ProcessLock(descriptor)
