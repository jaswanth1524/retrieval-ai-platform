"""Uploads a restart doesn't lose (IMPORT_SPOOL_DIR).

An upload is answered with 202 before it is indexed, and its bytes lived only in memory:
a restart lost every one still waiting. Each is now kept on disk, with a small record,
until its job ends; the next start queues what is left again under the same job id
(``api.startup.recovery``).

- The older of two uploads of one name never wins. ``ingest_sequencer`` decides that while
  the server runs, and it tells this module too: the kept file of an upload goes the moment
  a newer upload, or a delete, of its name is applied.
- A file that takes the server down with it is tried once more, not at every start: each
  try is counted on disk before it begins. One an orderly stop cut short doesn't count.
"""

from __future__ import annotations

import hashlib
import json
import logging
import os
import threading
from dataclasses import dataclass, replace
from pathlib import Path

from api.imports import spool_directory
from api.settings import AppSettings
from api.storage import low_on_space

logger = logging.getLogger(__name__)

# Beside the background imports' files, under names an older version leaves alone (it
# removes an import's record it doesn't know, with its file).
_BYTES_SUFFIX = ".upload"
_RECORD_SUFFIX = ".upload.json"
_PARTIAL_SUFFIX = ".upload.part"

# Times an upload may have begun without the server stopping in order, before it is given up.
MAX_TRIES = 2


@dataclass(frozen=True)
class UploadRecord:
    """What a restart needs to index an upload again, beside its bytes."""

    job_id: str
    filename: str
    workspace: str
    tags: tuple[str, ...] | None
    created_at: float
    size: int
    sha256: str
    # The order the uploads were admitted in: by server start, then within it. No clock,
    # which may be set back between two uploads.
    run: int = 1
    sequence: int = 0
    tries: int = 0


_lock = threading.Lock()
# Of this server start; above every record found at startup.
_run = 1
_stopping = False
# The uploads being indexed now.
_begun: set[KeptUpload] = set()


class KeptUpload:
    """One upload's bytes and record on disk."""

    def __init__(self, directory: Path, record: UploadRecord) -> None:
        self.directory = directory
        self.record = record
        self._lock = threading.Lock()
        self._gone = False

    @property
    def there(self) -> bool:
        """Whether the next start would still find it."""

        return not self._gone

    @property
    def bytes_path(self) -> Path:
        return self.directory / f"{self.record.job_id}{_BYTES_SUFFIX}"

    @property
    def record_path(self) -> Path:
        return self.directory / f"{self.record.job_id}{_RECORD_SUFFIX}"

    def _replace(self, path: Path, content: bytes) -> None:
        partial = self.directory / f"{path.name}{_PARTIAL_SUFFIX}"
        partial.write_bytes(content)
        os.replace(partial, path)

    def _write_record(self) -> None:
        self._replace(self.record_path, json.dumps(self.record.__dict__).encode())

    def write(self, content: bytes) -> None:
        # The record last: without one the bytes are a copy that never finished.
        self._replace(self.bytes_path, content)
        self._write_record()

    def read(self) -> bytes | None:
        """The bytes as they were sent; None when they are gone or damaged (the power
        went before they reached the disk)."""

        try:
            content = self.bytes_path.read_bytes()
        except OSError:
            return None
        return content if hashlib.sha256(content).hexdigest() == self.record.sha256 else None

    def _count(self, change: int) -> None:
        self.record = replace(self.record, tries=max(0, self.record.tries + change))
        self._write_record()

    def begin(self) -> None:
        """Count a try, before anything that could take the server down."""

        with self._lock:
            if self._gone:
                return
            with _lock:
                if _stopping:
                    return
                _begun.add(self)
            try:
                self._count(1)
            except OSError:
                # A try that can't be counted could be made at every start.
                logger.warning("Could not count a try of %r; not kept.", self.record.filename)
                self._remove()

    def undo_try(self) -> None:
        with self._lock:
            if self._gone:
                return
            try:
                self._count(-1)
            except OSError:
                logger.warning("Could not take back a try of %r.", self.record.filename)

    def leave(self) -> None:
        """Its job was cut short by a stop, and the next start goes on with it."""

        with _lock:
            # Not told of the stop yet (``stop`` takes back the tries of what it finds).
            early = self in _begun and not _stopping
            _begun.discard(self)
        if early:
            self.undo_try()

    def remove(self) -> None:
        """Its job has ended, or something newer took its name."""

        with self._lock:
            self._remove()

    def _remove(self) -> None:
        self._gone = True
        with _lock:
            _begun.discard(self)
        for path in (self.record_path, self.bytes_path):
            try:
                path.unlink(missing_ok=True)
            except OSError:
                logger.warning("Could not remove the kept upload %s.", path)


def directory_for(settings: AppSettings) -> Path | None:
    """Where uploads are kept while they wait; None without IMPORT_SPOOL_DIR, or while its
    disk is nearly full (MIN_FREE_BYTES): they are indexed all the same."""

    directory = spool_directory(settings.import_spool_dir)
    low = low_on_space(settings, directory)
    if low is not None:
        logger.warning("Uploads aren't kept for a restart while they wait: %s", low)
        return None
    return directory


def keep(
    directory: Path,
    *,
    job_id: str,
    filename: str,
    workspace: str,
    tags: tuple[str, ...] | None,
    created_at: float,
    sequence: int,
    content: bytes,
) -> KeptUpload | None:
    """Keep an accepted upload until its job ends. None when it can't be written (a full
    disk): it is indexed all the same, and only a restart before that loses it."""

    record = UploadRecord(
        job_id=job_id,
        filename=filename,
        workspace=workspace,
        tags=tags,
        created_at=created_at,
        size=len(content),
        sha256=hashlib.sha256(content).hexdigest(),
        run=_run,
        sequence=sequence,
    )
    kept = KeptUpload(directory, record)
    try:
        kept.write(content)
    except OSError as exc:
        logger.warning(
            "Could not keep the upload %r until it is indexed (%s): a restart before then "
            "loses it.",
            filename,
            exc.strerror or exc,
        )
        kept.remove()
        for path in (kept.bytes_path, kept.record_path):
            path.with_name(path.name + _PARTIAL_SUFFIX).unlink(missing_ok=True)
        return None
    return kept


def _read_record(path: Path) -> UploadRecord | None:
    try:
        found = json.loads(path.read_text(encoding="utf-8"))
        tags = found["tags"]
        return UploadRecord(
            # The file's own name: it is what is opened and removed.
            job_id=path.name.removesuffix(_RECORD_SUFFIX),
            filename=str(found["filename"]),
            workspace=str(found["workspace"]),
            tags=tuple(str(tag) for tag in tags) if tags is not None else None,
            created_at=float(found["created_at"]),
            size=int(found["size"]),
            sha256=str(found["sha256"]),
            run=int(found["run"]),
            sequence=int(found["sequence"]),
            tries=int(found["tries"]),
        )
    except (OSError, ValueError, TypeError, KeyError):
        return None


def leftover(directory: Path) -> list[KeptUpload]:
    """The uploads the last stop cut off, in the order they were sent. Called once, before
    this server takes any: what has no usable record is removed."""

    global _run, _stopping

    found = []
    for path in directory.glob(f"*{_RECORD_SUFFIX}"):
        record = _read_record(path)
        if record is not None:
            found.append(KeptUpload(directory, record))
    known = {path for kept in found for path in (kept.record_path, kept.bytes_path)}
    for pattern in (f"*{_BYTES_SUFFIX}", f"*{_RECORD_SUFFIX}", f"*{_PARTIAL_SUFFIX}"):
        for path in directory.glob(pattern):
            if path not in known:
                path.unlink(missing_ok=True)
    found.sort(key=lambda kept: (kept.record.run, kept.record.sequence))
    with _lock:
        _stopping = False
        _begun.clear()
        _run = max((kept.record.run for kept in found), default=0) + 1
    return found


def stopping() -> bool:
    with _lock:
        return _stopping


def stop() -> None:
    """The server is stopping in order: what it is indexing now isn't a try that took it
    down, though it may be cut short."""

    global _stopping

    with _lock:
        _stopping = True
        begun = list(_begun)
    for kept in begun:
        kept.undo_try()
