"""A spreadsheet's parsed tables, kept for a moment by its content.

A calculated answer reads its file twice: once to show the model the columns, once to work
the figure out. Parsing is nearly all of that time, so the tables of the first are kept for
the second (and for the next question about the same file). They are kept as bytes: every
use gets tables of its own, whichever thread it is in, and it is the parse process that
turns them into tables again, under its limits.
"""

from __future__ import annotations

import hashlib
import pickle
import time
from collections import OrderedDict
from collections.abc import Callable
from functools import partial
from threading import Lock

from api.parse_isolation import read_with_limit
from api.settings import AppSettings
from api.table_query import ParsedTables, read_tables

# All of them together, and one file's: past that it is parsed again.
MAX_BYTES = 64 * 1024 * 1024
MAX_ONE_BYTES = 32 * 1024 * 1024
# Long enough for the model to say what to calculate; a deleted file's are soon gone.
KEPT_SECONDS = 300.0


class KeptTables:
    """Bytes by key, the least recently used dropped first; safe across threads."""

    def __init__(
        self,
        max_bytes: int = MAX_BYTES,
        seconds: float = KEPT_SECONDS,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._max = max_bytes
        self._seconds = seconds
        self._clock = clock
        self._lock = Lock()
        self._held: OrderedDict[str, tuple[float, bytes]] = OrderedDict()
        self.size = 0

    def get(self, key: str) -> bytes | None:
        with self._lock:
            self._drop_old()
            found = self._held.get(key)
            if found is None:
                return None
            self._held.move_to_end(key)
            return found[1]

    def put(self, key: str, tables: bytes) -> None:
        with self._lock:
            self._drop_old()
            self._drop(key)
            if len(tables) > self._max:
                return
            self._held[key] = (self._clock(), tables)
            self.size += len(tables)
            while self.size > self._max:
                self._drop(next(iter(self._held)))

    def clear(self) -> None:
        with self._lock:
            self._held.clear()
            self.size = 0

    def _drop_old(self) -> None:
        before = self._clock() - self._seconds
        for key in [key for key, (at, _) in self._held.items() if at < before]:
            self._drop(key)

    def _drop(self, key: str) -> None:
        found = self._held.pop(key, None)
        if found is not None:
            self.size -= len(found[1])


kept = KeptTables()


def forget_tables() -> None:
    kept.clear()


def over_tables[T](
    work: Callable[[str, ParsedTables], T], filename: str, content: bytes, settings: AppSettings
) -> T:
    """``work`` (a module's function, or a ``partial`` of one) done on the file's tables,
    under a parse's limits."""

    key = _key(filename, content, settings)
    tables = kept.get(key)
    if tables is not None:
        return read_with_limit(partial(_work_on, work, tables), filename, b"", settings)
    result, tables = read_with_limit(partial(_parse_and_work, work), filename, content, settings)
    if tables is not None:
        kept.put(key, tables)
    return result


def _key(filename: str, content: bytes, settings: AppSettings) -> str:
    # The name too: a text file's table is called by it. And every setting, since several
    # decide what is read of a file.
    parts = (filename.encode("utf-8", "replace"), settings.model_dump_json().encode(), content)
    digest = hashlib.sha256()
    for part in parts:
        digest.update(hashlib.sha256(part).digest())
    return digest.hexdigest()


def _parse_and_work[T](
    work: Callable[[str, ParsedTables], T], filename: str, content: bytes, settings: AppSettings
) -> tuple[T, bytes | None]:
    parsed = read_tables(filename, content, settings)
    # Before the work, which may change them.
    tables: bytes | None
    try:
        tables = pickle.dumps(parsed, protocol=pickle.HIGHEST_PROTOCOL)
    except MemoryError:
        tables = None  # PARSE_MEMORY_LIMIT_MB: there is room for the figure alone
    if tables is not None and len(tables) > MAX_ONE_BYTES:
        tables = None
    return work(filename, parsed), tables


def _work_on[T](
    work: Callable[[str, ParsedTables], T],
    tables: bytes,
    filename: str,
    content: bytes,
    settings: AppSettings,
) -> T:
    # Bytes this server made itself (``_parse_and_work``), never a file's.
    return work(filename, pickle.loads(tables))  # noqa: S301
