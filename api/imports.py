"""Zips and backups imported in the background (``background=true`` on
``POST /documents/archive``, ``POST /import`` and ``POST /backups/{name}/restore``).

A zip or a backup holds more documents than the indexing queue does (50 jobs at once by
default), so a request imported only the first batch and listed the rest as ``deferred``
for the caller to send again. In the background, the upload is spooled to a temporary
file and its documents are fed to the queue as room frees — waiting instead of
deferring — one import at a time. ``GET /documents/imports[/{id}]`` follows one and
``DELETE`` stops it (documents already queued stay queued). It ends when its jobs have
(``api/import_feed.py``), waiting out Qdrant or the embedding model being away. Kept in
memory, the newest
``MAX_IMPORTS_KEPT`` of them: a restart forgets them (and stops a running one).

With ``IMPORT_SPOOL_DIR`` set, the spooled file is kept there with a small record of
what it is (``remember``), and an import a restart cut off runs again at startup
(``main.resume_imports``): what it had finished is written beside the record
(``ImportProgress``), so it goes on from there, and leaves a document changed since alone.
"""

from __future__ import annotations

import contextvars
import io
import json
import logging
import os
import shutil
import tempfile
import threading
import time
import uuid
from collections import OrderedDict
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from pathlib import Path
from typing import IO

from fastapi import UploadFile

from api.notify import notify

logger = logging.getLogger(__name__)

MAX_IMPORTS_KEPT = 50
# How often an import waiting for room in the indexing queue looks again.
ROOM_WAIT_SECONDS = 2.0
# Problems kept per import.
_MAX_PROBLEMS = 50


@dataclass
class BackgroundImport:
    id: str
    # "archive" (a zip of documents), "restore" (a backup), "rebuild" or "migrate".
    kind: str
    # The zip's or backup's name.
    name: str
    workspace: str
    collection: str
    started_at: float
    queued: int = 0
    skipped: int = 0
    failed: int = 0
    # Of those queued, whose jobs have ended with the document indexed.
    indexed: int = 0
    # What it is waiting for, while Qdrant or the embedding model is away.
    waiting_for: str | None = None
    finished_at: float | None = None
    problems: list[str] = field(default_factory=list)
    cancel: threading.Event = field(default_factory=threading.Event, repr=False)
    # It ended on an error (a backup that isn't one, an index it can't write to):
    # nothing, or not everything, was queued.
    errored: bool = False
    # Started again at startup, after a restart cut the first run off.
    resumed: bool = False
    # Stopped by the server shutting down, not by anyone asking.
    interrupted: bool = False
    # It gave up waiting for Qdrant or the model: its file is kept for the next start.
    paused: bool = False
    # Its turn on the import thread has come (one runs at a time).
    began: bool = False
    # What a cancel before its turn runs: its cleanup (a resumable one's spooled file
    # and record too, which a shutdown keeps).
    on_cancel: Callable[[], None] = field(default=lambda: None, repr=False, compare=False)

    @property
    def state(self) -> str:
        if self.finished_at is None:
            if self.cancel.is_set():
                return "cancelling"
            # Behind another import on the one import thread: not running yet.
            return "running" if self.began else "waiting"
        if self.errored:
            return "failed"
        return "cancelled" if self.cancel.is_set() else "done"

    @property
    def shown_problems(self) -> list[str]:
        """``problems``, and first what it is waiting for now."""

        waiting = self.waiting_for
        return [*([waiting] if waiting else []), *self.problems]

    def note(self, problem: str) -> None:
        if len(self.problems) < _MAX_PROBLEMS:
            self.problems.append(problem[:300])


class ImportPausedError(RuntimeError):
    """Qdrant or the embedding model stayed away for too long: the import stops, and goes
    on at the next start when its file is kept."""


_lock = threading.Lock()
_imports: OrderedDict[str, BackgroundImport] = OrderedDict()
_pool: ThreadPoolExecutor | None = None
# Imports submitted and not yet started, with their cleanup.
_waiting: list[tuple[BackgroundImport, Callable[[], None]]] = []


# Set by ``shutdown``: an import started while the lifespan exits is refused, not run
# on a new pool nothing would shut down (the process would wait for it at exit).
_closed = False


def _executor() -> ThreadPoolExecutor:
    global _pool
    with _lock:
        if _closed:
            raise RuntimeError("background imports are shut down")
        if _pool is None:
            _pool = ThreadPoolExecutor(max_workers=1, thread_name_prefix="docrag-import")
        return _pool


def reopen() -> None:
    """Take imports again (the lifespan's start; an app may be started again in one
    process, as the tests do)."""

    global _closed
    with _lock:
        _closed = False


def waiting_imports() -> int:
    """Background imports queued that haven't begun."""

    with _lock:
        return len(_waiting)


def start(
    kind: str,
    name: str,
    workspace: str,
    collection: str,
    run: Callable[[BackgroundImport], None],
    cleanup: Callable[[], None] = lambda: None,
    *,
    resumable: bool = False,
    resumed: bool = False,
) -> BackgroundImport:
    """Run ``run(status)`` on the import thread; ``cleanup`` (the spooled file's removal)
    runs after it however it ends, or at once when it can't start. A ``resumable`` one
    the server's shutdown stops keeps its spooled file, for the next start."""

    status = BackgroundImport(
        id=str(uuid.uuid4()),
        kind=kind,
        name=name,
        workspace=workspace,
        collection=collection,
        started_at=time.time(),
        resumed=resumed,
    )
    with _lock:
        _imports[status.id] = status
        while len(_imports) > MAX_IMPORTS_KEPT:
            oldest = next((k for k, v in _imports.items() if v.finished_at is not None), None)
            if oldest is None:
                break
            del _imports[oldest]

    def task() -> None:
        with _lock:
            if entry in _waiting:
                _waiting.remove(entry)
            else:
                return  # shut down before its turn (its cleanup ran there)
        status.began = True
        try:
            # Cancelled while it waited its turn: nothing to run.
            if not status.cancel.is_set():
                run(status)
        except ImportPausedError as exc:
            status.errored = status.paused = True
            logger.warning("Background %s import %s stopped waiting: %s.", kind, name, exc)
            then = (
                "it goes on from here at the server's next start"
                if resumable
                else "send it again: what is indexed already is left as it is"
            )
            status.note(f"The import stopped, after waiting too long: {exc}; {then}.")
        except Exception as exc:  # noqa: BLE001 - reported on the import, not raised
            logger.exception("Background %s import %s failed.", kind, name)
            # An HTTPException carries the message a request would have answered with.
            reason = getattr(exc, "detail", None) or f"{type(exc).__name__}: {exc}"
            status.errored = True
            status.note(f"The import stopped: {reason}")
        finally:
            # Cleaned up first: a finished import's spooled file is gone.
            try:
                if not (resumable and (status.interrupted or status.paused)):
                    cleanup()
            finally:
                status.finished_at = time.time()
                _report(status)

    # The request's context (its id, the audit actor) goes with the work.
    context = contextvars.copy_context()
    status.on_cancel = cleanup
    entry = (status, (lambda: None) if resumable else cleanup)
    with _lock:
        _waiting.append(entry)
    try:
        _executor().submit(context.run, task)
    except RuntimeError:  # shutting down
        with _lock:
            still_waiting = entry in _waiting
            if still_waiting:
                _waiting.remove(entry)
        # shutdown() took the entry first: it already ended it and ran its cleanup.
        if still_waiting:
            status.cancel.set()
            status.finished_at = time.time()
            # A resumable import keeps its spooled file for the next start, as one the
            # shutdown found waiting does (its cleanup is the no-op in ``entry``).
            if resumable:
                status.interrupted = True
            entry[1]()
    return status


def _report(status: BackgroundImport) -> None:
    """Tell NOTIFY_URL how a background import ended: ``import_failed`` when it stopped
    on an error or some documents failed, else ``import_finished`` — they run for
    minutes to hours, and polling was the only way to find out. A shutdown's stop is
    not an ending (the import resumes at the next start)."""

    if status.interrupted:
        return
    where = f" in workspace '{status.workspace}'" if status.workspace else ""
    summary = (
        f"{status.queued} queued, {status.indexed} indexed, {status.skipped} skipped, "
        f"{status.failed} failed" + (f"; {status.problems[0]}" if status.problems else "")
    )
    try:
        if status.errored or status.failed:
            notify(
                "import_failed",
                f"The {status.kind} import '{status.name}'{where} {status.state}: {summary}",
            )
        else:
            notify(
                "import_finished",
                f"The {status.kind} import '{status.name}'{where} {status.state}: {summary}",
            )
    except Exception:  # noqa: BLE001 - a notification never fails the import it reports
        logger.warning("Could not report the end of import %s.", status.id, exc_info=True)


def spool_directory(setting: str) -> Path | None:
    """IMPORT_SPOOL_DIR as a directory that exists, or None when it isn't set."""

    if not setting:
        return None
    directory = Path(setting)
    directory.mkdir(parents=True, exist_ok=True)
    return directory


_RECORD_SUFFIX = ".import.json"
# A spooled file with no record is a copy that never finished (or whose import did):
# removed once it is this old.
STALE_SPOOL_SECONDS = 3600.0


def remember(directory: Path, record: dict[str, object], spool: Path | None = None) -> Path:
    """Write what a restart needs to run this import again: ``record`` (its kind, name,
    workspace, arguments) beside ``spool`` — or on its own, for an import that reads a
    file kept elsewhere (a stored backup). The record's path."""

    path = (
        spool.with_name(spool.name + _RECORD_SUFFIX)
        if spool is not None
        else directory / f"{uuid.uuid4().hex}{_RECORD_SUFFIX}"
    )
    stored = {
        "sent": time.time(),
        **record,
        "spool": spool.name if spool is not None else None,
    }
    partial = path.with_name(path.name + ".part")
    partial.write_text(json.dumps(stored), encoding="utf-8")
    os.replace(partial, path)
    return path


_PROGRESS_SUFFIX = ".progress"


def forget(record: Path | None) -> None:
    """Remove an import's record and what it had written down of its progress."""

    if record is not None:
        record.unlink(missing_ok=True)
        record.with_name(record.name + _PROGRESS_SUFFIX).unlink(missing_ok=True)


class ImportProgress:
    """What an import had when it began and how each document ended, beside its record: a
    restart goes on from there. One JSON line per fact, added as it happens; one a kill
    cut short is left out when it is read again. Without a record it is only kept in
    memory."""

    def __init__(self, path: Path | None) -> None:
        self.path = path
        self._began: dict[str, dict[str, str | None]] = {}
        self._results: dict[str, dict[str, tuple[str, str | None]]] = {}
        self._reached: set[tuple[str, str]] = set()
        # Something was written by an earlier run.
        self.resumed = False
        if path is None:
            return
        try:
            lines = path.read_text(encoding="utf-8").splitlines()
        except (OSError, ValueError):
            return
        for line in lines:
            try:
                kind, part, *rest = json.loads(line)
                if kind == "begin":
                    self._began[part] = dict(rest[0])
                elif kind == "end":
                    name, result, problem = rest
                    self._results.setdefault(part, {})[name] = (result, problem)
                elif kind == "reached":
                    self._reached.add((part, rest[0]))
            except (ValueError, TypeError, IndexError):
                continue  # cut short
        self.resumed = bool(lines)

    @classmethod
    def beside(cls, record: Path | None) -> ImportProgress:
        if record is None:
            return cls(None)
        return cls(record.with_name(record.name + _PROGRESS_SUFFIX))

    def _write(self, *fact: object) -> None:
        if self.path is None:
            return
        try:
            # The newline first: a line cut short by a kill doesn't take this one along.
            with self.path.open("a", encoding="utf-8") as handle:
                handle.write("\n" + json.dumps(fact))
        except OSError:  # a full disk: a restart does a little again
            logger.warning("Could not write an import's progress to %s.", self.path)

    def began(self, part: str) -> dict[str, str | None] | None:
        """The documents there were when ``part`` (a workspace of a bundle; "" else)
        began, by name, each with its content hash; None when it hasn't."""

        return self._began.get(part)

    def begin(self, part: str, names: dict[str, str | None]) -> None:
        self._began[part] = names
        self._write("begin", part, names)

    def results(self, part: str) -> dict[str, tuple[str, str | None]]:
        """How each document that ended did: ("indexed", "skipped" or "failed", why)."""

        return self._results.get(part, {})

    def ended(self, part: str, name: str, result: str, problem: str | None = None) -> None:
        self._results.setdefault(part, {})[name] = (result, problem)
        self._write("end", part, name, result, problem)

    def reached(self, part: str, step: str) -> bool:
        return (part, step) in self._reached

    def reach(self, part: str, step: str) -> None:
        self._reached.add((part, step))
        self._write("reached", part, step)

    def of(self, part: str) -> ProgressPart:
        return ProgressPart(self, part)


@dataclass(frozen=True)
class ProgressPart:
    """``ImportProgress`` of one part."""

    whole: ImportProgress
    part: str = ""

    def began(self) -> dict[str, str | None] | None:
        return self.whole.began(self.part)

    def begin(self, names: dict[str, str | None]) -> None:
        self.whole.begin(self.part, names)

    def results(self) -> dict[str, tuple[str, str | None]]:
        return self.whole.results(self.part)

    def ended(self, name: str, result: str, problem: str | None = None) -> None:
        self.whole.ended(self.part, name, result, problem)


def leftover(directory: Path) -> list[tuple[Path, dict[str, object], Path | None]]:
    """The imports a restart cut off, first sent first: each record's path, its contents
    and its spooled file (None when it has none). A record whose spooled file is gone, or
    that can't be read, is removed; so are spooled files with no record, once stale."""

    found: list[tuple[Path, dict[str, object], Path | None]] = []
    recorded: set[str] = set()
    for path in sorted(directory.glob(f"*{_RECORD_SUFFIX}")):
        try:
            record = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            record = None
        if not isinstance(record, dict):
            forget(path)
            continue
        spool_name = record.get("spool")
        spool = directory / Path(str(spool_name)).name if spool_name else None
        if spool is not None and not spool.is_file():
            forget(path)
            continue
        if spool is not None:
            recorded.add(spool.name)
        found.append((path, record, spool))
    found.sort(key=lambda item: _sent_at(item[1]))
    for progress in directory.glob(f"*{_RECORD_SUFFIX}{_PROGRESS_SUFFIX}"):
        if not progress.with_name(progress.name[: -len(_PROGRESS_SUFFIX)]).exists():
            progress.unlink(missing_ok=True)
    cutoff = time.time() - STALE_SPOOL_SECONDS
    for stray in directory.glob("docrag-*.zip"):
        try:
            if stray.name not in recorded and stray.stat().st_mtime < cutoff:
                stray.unlink()
        except OSError:
            logger.warning("Could not remove the stale spooled import %s.", stray)
    return found


def _sent_at(record: dict[str, object]) -> float:
    sent = record.get("sent")  # none in a record an older version wrote: before the rest
    return float(sent) if isinstance(sent, int | float) else 0.0


def spool_upload(source: IO[bytes], prefix: str, directory: Path | None = None) -> Path:
    """``source`` copied to a temporary file the import thread reads after the request
    (in ``directory``: IMPORT_SPOOL_DIR, else the system's); a copy that fails (a full
    disk) leaves no partial file behind."""

    handle = tempfile.NamedTemporaryFile(prefix=prefix, suffix=".zip", delete=False, dir=directory)
    path = Path(handle.name)
    try:
        with handle:
            shutil.copyfileobj(source, handle, length=1 << 20)
    except BaseException:
        path.unlink(missing_ok=True)
        raise
    return path


def adopt_upload(upload: UploadFile) -> IO[bytes]:
    """The file an upload was received into, taken over for the import thread (which
    closes it, and so removes it): the request's own cleanup closes a stand-in. Saves a
    second copy of a large upload in the same temp directory."""

    held = upload.file
    upload.file = io.BytesIO()
    held.seek(0)
    return held


# Tries at queueing one document when room keeps going to uploads between the check
# and the reservation (a 503 each time): then it is given up on, and noted.
ENQUEUE_ATTEMPTS = 5


def wait_for_room(
    has_room: Callable[[int], bool],
    size: int,
    status: BackgroundImport,
    sleep: Callable[[float], None] = time.sleep,
) -> bool:
    """Wait until the indexing queue has room for ``size`` bytes; False when the import
    was cancelled meanwhile."""

    while not has_room(size):
        if status.cancel.is_set():
            return False
        sleep(ROOM_WAIT_SECONDS)
    return not status.cancel.is_set()


def status_of(import_id: str, workspace: str) -> BackgroundImport | None:
    """An import of ``workspace``'s (another workspace's reads as unknown)."""

    with _lock:
        found = _imports.get(import_id)
    return found if found is not None and found.workspace == workspace else None


def imports_of(workspace: str) -> list[BackgroundImport]:
    """``workspace``'s remembered imports, newest first."""

    with _lock:
        return [s for s in reversed(_imports.values()) if s.workspace == workspace]


def cancel(status: BackgroundImport) -> None:
    """Stop ``status``'s import before its next document. One still waiting behind
    another ends now (its slot among MAX_WAITING_IMPORTS freed, its workspace deletable,
    its spooled file removed), not when the import thread reaches it, hours later."""

    status.cancel.set()
    with _lock:
        entry = next((item for item in _waiting if item[0] is status), None)
        if entry is None or status.began:
            return
        _waiting.remove(entry)
    try:
        status.on_cancel()
    finally:
        status.finished_at = time.time()
        _report(status)


def migrating() -> bool:
    """A migration bundle is being unpacked: it creates and fills workspaces of its own,
    which no collection check names."""

    with _lock:
        return any(s.kind == "migrate" and s.finished_at is None for s in _imports.values())


def importing_into(collection: str) -> bool:
    """An import into ``collection`` is still running (its workspace can't be deleted)."""

    with _lock:
        return any(s.collection == collection and s.finished_at is None for s in _imports.values())


def shutdown() -> None:
    """Stop every running import (the lifespan's exit): they stop between documents."""

    global _pool, _closed
    with _lock:
        _closed = True
        for status in _imports.values():
            if status.finished_at is None:
                status.interrupted = True
                status.cancel.set()
        pool, _pool = _pool, None
        waiting, _waiting[:] = list(_waiting), []
    if pool is not None:
        pool.shutdown(wait=False, cancel_futures=True)
    # An import still queued behind the one worker never ran: it ends here, and its
    # spooled file goes with it.
    for status, cleanup in waiting:
        if status.finished_at is None:
            status.finished_at = time.time()
            cleanup()
