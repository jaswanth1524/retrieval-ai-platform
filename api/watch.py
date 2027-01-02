"""Index a folder as it changes (WATCH_DIR, off by default).

A poller, not a filesystem-event listener: it works the same on a Docker bind mount, a
network share and macOS, where inotify-style events are unreliable or absent, and needs
no extra dependency. Every ``WATCH_INTERVAL_SECONDS`` it lists the folder (recursively,
supported types only, dotfiles skipped) and:

- indexes a file the index doesn't have, or one whose size or modification time no
  longer matches what was indexed — through the same backlog, job and sequencing as an
  upload — once it has stayed unchanged for one interval (a file still being copied in
  is not read half-written);
- with ``WATCH_DELETE_MISSING``, deletes the document of a file that has disappeared —
  only documents this watcher has itself seen in the folder, never an upload from
  elsewhere that merely shares nothing with it, and never in a pass that could not read
  the whole folder (a subfolder it may not list). A deletion that may be a share that
  dropped, or that takes most of the folder at once, is held until someone allows it
  (``scan_now``).

Only regular files are read: a symbolic link is skipped (it could point anywhere on the
server, ``/dev/zero`` included), and so is a FIFO, socket or device.

Documents are stored by file name, as uploads are: two files with the same name in
different subfolders are one document, so the second is skipped with a warning.
"""

from __future__ import annotations

import fnmatch
import logging
import os
import stat
import threading
import time
from collections.abc import Callable, Collection, Iterable
from dataclasses import dataclass, field
from pathlib import Path
from typing import NamedTuple, Protocol

from fastapi import HTTPException

from api.background import BackgroundLoop
from api.backoff import doubled_wait
from api.document_names import FilenameConflictError
from api.documents import (
    SUPPORTED_EXTENSIONS,
    DocumentError,
    DocumentNotFoundError,
    validate_document_name,
    validate_upload_filename,
)
from api.metrics import watch_files
from api.notify import notify
from api.settings import AppSettings
from api.watch_places import FolderPlaces
from api.workspaces import WorkspaceClosingError

logger = logging.getLogger(__name__)

# Distinct folder problems remembered (to be said once each) before they are forgotten.
_MAX_REPORTED = 1000

# This many documents, and more than half of those seen, gone in one pass is held: more
# often a share, a sync tool or a slip than something meant.
MASS_DELETE_DOCUMENTS = 10


@dataclass(frozen=True)
class FileState:
    path: Path
    size: int
    mtime: float
    # The st_dev of the folder it is in (None: not a file on a disk).
    device: int | None = None


# What the watcher needs from the app, as plain callables, so it is testable without one.
ListIndexed = Callable[[], dict[str, float | None]]  # filename -> uploaded_at
# (name, content, mtime) -> the job id: the document is stamped with the file's mtime
# as its uploaded_at, which is how the next pass knows it is current. Raises
# HTTPException(503) when the backlog is full (507 when the disk is: MIN_FREE_BYTES),
# another HTTPException or a DocumentError when the file is refused.
Enqueue = Callable[[str, bytes, float], "str | None"]
Delete = Callable[[str], None]
# The indexed documents this folder indexed (in any run): the ones it may delete when
# their file is gone, though this run never saw the file (it went while the API was
# down).
ListOwned = Callable[[], set[str]]


class WatchedJob(NamedTuple):
    """What the watcher needs to know about one of its jobs."""

    state: str
    error: str | None = None
    cancelled: bool = False
    # Failed because of the file itself (it can't be parsed, is empty or unsupported):
    # sending the same bytes again would fail the same way.
    permanent: bool = False
    # Failed because Qdrant or the embedding model couldn't be reached: nothing to do
    # with the file, so "scan now" tries it again even after it was given up on.
    outage: bool = False


# job id -> its job, or None once the job store has let it go.
JobLookup = Callable[[str], "WatchedJob | None"]


@dataclass
class _Retry:
    signature: tuple[int, float]
    attempts: int
    next_at: float
    error: str


@dataclass(frozen=True)
class WatchRetryStatus:
    filename: str
    attempts: int
    # Wall clock (time.time()), for the status response.
    next_attempt_at: float
    error: str


@dataclass(frozen=True)
class WatchStatus:
    """The watcher as of its last pass (GET /watch)."""

    folder: str
    last_scan_at: float | None
    files: int
    problems: list[str]
    deferred: list[str]
    retrying: list[WatchRetryStatus]
    gave_up: list[str]
    # Documents whose files are gone but which are kept, because they may not have been
    # deleted, and why; ``scan_now(allow_deletions=True)`` lets the next pass delete them.
    held_deletions: list[str] = field(default_factory=list)
    held_reason: str | None = None


@dataclass(frozen=True)
class WatchFolder:
    """One watched folder and the workspace it indexes into ("" = the default), with
    its own WATCH_INCLUDE / WATCH_EXCLUDE patterns (None: the global ones)."""

    path: str
    workspace: str
    include: str | None = None
    exclude: str | None = None

    def settings_update(self) -> dict[str, str]:
        """What this folder's watcher runs with, over the server's settings."""

        update = {"watch_dir": self.path, "watch_workspace": self.workspace}
        if self.include is not None:
            update["watch_include"] = self.include
        if self.exclude is not None:
            update["watch_exclude"] = self.exclude
        return update


def watch_folders(settings: AppSettings) -> list[WatchFolder]:
    """WATCH_DIR (into WATCH_WORKSPACE) and every WATCH_DIRS entry, in that order.
    ``RuntimeError`` (startup stops, naming the setting) for an entry without a path,
    the same folder twice, a folder inside another, or two folders into one workspace
    — two watchers would index (and delete) the same files or names."""

    folders: list[WatchFolder] = []
    if settings.watch_dir:
        folders.append(WatchFolder(settings.watch_dir, settings.watch_workspace.strip()))
    for entry in settings.watch_dirs.split(";"):
        if not entry.strip():
            continue
        # "path=>workspace|include=*.pdf,*.md|exclude=drafts/*": options after a "|".
        target, *options = entry.split("|")
        path, _, workspace = target.partition("=>")
        if not path.strip():
            raise RuntimeError(f"WATCH_DIRS: an entry has no folder ({entry.strip()!r}).")
        patterns: dict[str, str] = {}
        for option in options:
            name, equals, value = option.partition("=")
            name = name.strip().lower()
            if not equals or name not in ("include", "exclude"):
                raise RuntimeError(
                    f"WATCH_DIRS: {option.strip()!r} is not include=… or exclude=… "
                    f"(in {entry.strip()!r})."
                )
            patterns[name] = value.strip()
        folders.append(
            WatchFolder(
                path.strip(),
                workspace.strip(),
                include=patterns.get("include"),
                exclude=patterns.get("exclude"),
            )
        )
    resolved = [Path(folder.path).resolve() for folder in folders]
    for index, first in enumerate(resolved):
        for second in resolved[index + 1 :]:
            if first == second or first in second.parents or second in first.parents:
                raise RuntimeError(
                    f"WATCH_DIRS: {first} and {second} overlap; each folder can be "
                    "watched once, and not inside another watched one."
                )
    # Two folders into one workspace: a file name in both would be indexed from each in
    # turn forever, and deleting it from one folder would delete the other's document.
    by_workspace: dict[str, Path] = {}
    for folder, where in zip(folders, resolved, strict=True):
        other = by_workspace.setdefault(folder.workspace, where)
        if other != where:
            raise RuntimeError(
                f"WATCH_DIRS: {other} and {where} both feed the "
                f"{folder.workspace or 'default'} workspace; give each folder its own "
                "workspace (path=>workspace), or watch one folder holding both."
            )
    return folders


def watched_workspaces(settings: AppSettings) -> set[str]:
    """The workspaces watched folders, S3_BUCKET and IMAP_HOST index into ("" for the
    default)."""

    others = {workspace for _, _, workspace in _remote_sources(settings)}
    try:
        return {folder.workspace for folder in watch_folders(settings)} | others
    except RuntimeError:
        return others


def _remote_sources(settings: AppSettings) -> list[tuple[str, str, str]]:
    """The bucket and the mailbox that are set: (what sets it, what sets its workspace,
    that workspace)."""

    sources = [
        ("S3_BUCKET", "S3_WORKSPACE", settings.s3_bucket, settings.s3_workspace),
        ("IMAP_HOST", "IMAP_WORKSPACE", settings.imap_host, settings.imap_workspace),
    ]
    return [(name, setting, ws.strip()) for name, setting, on, ws in sources if on.strip()]


def check_source_workspaces(settings: AppSettings) -> None:
    """``RuntimeError`` (startup stops) when the bucket or the mailbox indexes into a
    workspace another watched source also feeds: a name in both would be indexed from each
    in turn, and each source's deletions would remove the other's documents."""

    fed = {
        folder.workspace: (
            f"the watched folder {folder.path}",
            "WATCH_WORKSPACE / path=>workspace",
        )
        for folder in watch_folders(settings)
    }
    for name, setting, workspace in _remote_sources(settings):
        if workspace in fed:
            other, its_setting = fed[workspace]
            raise RuntimeError(
                f"{name} and {other} both feed the {workspace or 'default'} workspace; "
                f"give one of them its own ({setting}, or {its_setting})."
            )
        fed[workspace] = (name, setting)


class UnreadableFileError(DocumentError):
    """A watched file that is not a regular file, or grew past the upload limit."""


class FolderScan(NamedTuple):
    """One listing of the folder: supported files by stored name, the problems found (as
    log-ready strings), and whether part of the folder could not be read at all."""

    files: dict[str, FileState]
    problems: list[str]
    incomplete: bool


def glob_patterns(value: str) -> tuple[str, ...]:
    """WATCH_INCLUDE / WATCH_EXCLUDE as patterns (comma-separated, blanks dropped)."""

    return tuple(pattern.strip() for pattern in value.split(",") if pattern.strip())


@dataclass(frozen=True)
class PathFilter:
    """Which files under the folder are watched (WATCH_INCLUDE / WATCH_EXCLUDE).

    A pattern without "/" matches a file (or directory) name, one with "/" the path
    relative to the folder, both case-sensitively as on a Linux disk.
    """

    include: tuple[str, ...] = ()
    exclude: tuple[str, ...] = ()

    @staticmethod
    def _matches(relative: str, patterns: tuple[str, ...]) -> bool:
        name = relative.rsplit("/", 1)[-1]
        return any(
            fnmatch.fnmatchcase(relative if "/" in pattern else name, pattern)
            for pattern in patterns
        )

    def keeps_file(self, relative: str) -> bool:
        if self.include and not self._matches(relative, self.include):
            return False
        return not self._matches(relative, self.exclude)

    def keeps_directory(self, relative: str) -> bool:
        # Only exclusions prune a directory: an include pattern names files.
        return not self._matches(relative, self.exclude)

    def keeps_path(self, relative: str) -> bool:
        """``keeps_file``, and no folder on the way there excluded: for a source listed
        flat (a bucket), where there is no walk to prune."""

        parts = relative.split("/")
        return self.keeps_file(relative) and all(
            self.keeps_directory("/".join(parts[:end])) for end in range(1, len(parts))
        )


def _shown(path: Path | str) -> str:
    """``path`` as text that can be sent: a name that isn't UTF-8 reads as surrogate
    escapes, which no JSON answer can carry."""

    return os.fsencode(path).decode("utf-8", "replace")


def scan_folder(
    root: Path,
    max_bytes: int,
    path_filter: PathFilter | None = None,
    *,
    keep_paths: bool = False,
) -> FolderScan:
    """Supported regular files under ``root`` by stored name, and the problems found
    (duplicate names, unusable names, links and special files, files over the upload
    limit).

    ``incomplete`` is set when a directory could not be listed or a file could not be
    looked at: the files in it are then missing from ``files`` without having gone
    anywhere, so nothing may be deleted on the strength of this scan.
    """

    found: dict[str, FileState] = {}
    problems: list[str] = []
    incomplete = False

    def unreadable_directory(exc: OSError) -> None:
        nonlocal incomplete
        incomplete = True
        problems.append(f"{_shown(exc.filename or root)}: cannot be listed ({exc.strerror or exc})")

    # followlinks stays False: a linked directory is not descended into, for the same
    # reason linked files are skipped below.
    keep = path_filter or PathFilter()
    for directory, subdirectories, filenames in os.walk(root, onerror=unreadable_directory):
        under = Path(directory).relative_to(root).as_posix()
        prefix = "" if under == "." else f"{under}/"
        try:
            # Before its files are looked at: a share that drops after this was still
            # there when they were.
            device = os.stat(directory).st_dev
        except OSError as exc:
            unreadable_directory(exc)
            subdirectories.clear()
            continue
        subdirectories[:] = sorted(
            d for d in subdirectories if not d.startswith(".") and keep.keeps_directory(prefix + d)
        )
        for name in sorted(filenames):
            # "~$report.docx": the lock file Office keeps beside an open document — it
            # never parses, and would be given up on every time the document is opened.
            if (
                name.startswith((".", "~$"))
                or Path(name).suffix.lower() not in SUPPORTED_EXTENSIONS
            ):
                continue
            # Left out by WATCH_INCLUDE / WATCH_EXCLUDE: not seen at all, so never deleted.
            if not keep.keeps_file(prefix + name):
                continue
            path = Path(directory) / name
            try:
                info = path.lstat()  # the link itself, never what it points at
                # With WATCH_KEEP_PATHS a file is named by its path under the folder.
                stored = (
                    validate_document_name(prefix + name)
                    if keep_paths
                    else validate_upload_filename(name)
                )
            except FileNotFoundError:
                continue  # removed since the directory was listed: it is gone
            except OSError as exc:
                incomplete = True
                problems.append(f"{_shown(path)}: {exc}")
                continue
            except DocumentError as exc:
                problems.append(f"{_shown(path)}: {exc}")
                continue
            if stat.S_ISLNK(info.st_mode):
                problems.append(f"{_shown(path)}: a symbolic link; only regular files are indexed")
                continue
            if not stat.S_ISREG(info.st_mode):
                problems.append(f"{_shown(path)}: not a regular file")
                continue
            if info.st_size > max_bytes:
                problems.append(f"{_shown(path)}: larger than MAX_UPLOAD_BYTES ({max_bytes})")
                continue
            if stored in found:
                problems.append(f"{_shown(path)}: another file is already indexed as '{stored}'")
                continue
            found[stored] = FileState(path, info.st_size, info.st_mtime, device)
    return FolderScan(found, problems, incomplete)


def names_on_disk(root: Path, *, keep_paths: bool = False) -> set[str] | None:
    """The stored name of every file under ``root`` — whatever its type, its size or
    WATCH_INCLUDE / WATCH_EXCLUDE say, links included; None when part of the folder
    can't be listed. Hidden files and folders aren't looked at: moving a file into one
    takes it out of the watched folder.

    What a deletion is checked against: ``scan_folder`` leaves out a file that is
    filtered, too large now or replaced by a link, and a document whose file is still
    there must not be deleted for that."""

    names: set[str] = set()
    failed = False

    def unreadable(exc: OSError) -> None:
        nonlocal failed
        failed = True

    for directory, subdirectories, filenames in os.walk(root, onerror=unreadable):
        subdirectories[:] = [d for d in subdirectories if not d.startswith(".")]
        under = Path(directory).relative_to(root).as_posix()
        prefix = "" if under == "." or not keep_paths else f"{under}/"
        for name in filenames:
            if name.startswith("."):
                continue
            try:
                names.add(
                    validate_document_name(prefix + name)
                    if keep_paths
                    else validate_upload_filename(name)
                )
            except DocumentError:
                names.add(prefix + name)
    return None if failed else names


def read_regular_file(path: Path, max_bytes: int) -> bytes:
    """``path``'s bytes, refusing anything but a regular file of at most ``max_bytes``.

    The listing's lstat is not enough on its own: the file can be swapped for a link or
    a FIFO between it and the read. So the open refuses to follow a link (O_NOFOLLOW),
    cannot block on a FIFO (O_NONBLOCK), and what was actually opened is checked again
    before a byte is read; the read itself stops one byte past the limit, so a file that
    grew (or never ends) is never read whole.
    """

    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
    fd = os.open(path, flags)
    with os.fdopen(fd, "rb") as handle:
        if not stat.S_ISREG(os.fstat(handle.fileno()).st_mode):
            raise UnreadableFileError(f"{path} is not a regular file.")
        content = handle.read(max_bytes + 1)
    if len(content) > max_bytes:
        raise UnreadableFileError(f"{path} is larger than MAX_UPLOAD_BYTES ({max_bytes}).")
    return content


class WatchSource(Protocol):
    """Where a watcher's files are: a local folder (``LocalFolder``), an S3-compatible
    bucket (``api.s3_source.S3Source``) or a mailbox (``api.imap_source.ImapSource``)."""

    # What it is called in logs and its status.
    label: str
    # What its documents are marked as indexed from: only those are its to delete.
    owner: str

    def available(self) -> str | None:
        """Why nothing can be watched now (said in the status), or None."""
        ...

    def scan(self, max_bytes: int, path_filter: PathFilter, *, keep_paths: bool) -> FolderScan: ...

    def read(self, state: FileState, max_bytes: int) -> bytes: ...

    def present_names(self, *, keep_paths: bool) -> set[str] | None:
        """Every name there, watched or not (None when it can't be listed): a file only
        filtered out keeps its document."""
        ...

    def doubts(
        self, files: dict[str, FileState], missing: list[str], *, keep_paths: bool
    ) -> dict[str, str]:
        """Which of ``missing`` may be out of the listing without having been deleted, and
        why. Called on every pass, with what it listed (``files``)."""
        ...

    def finished(self) -> None:
        """A pass is over: nothing more is listed or read until the next one."""
        ...


class LocalFolder:
    """WATCH_DIR's folder as a ``WatchSource``."""

    def __init__(self, root: Path) -> None:
        self._root = root
        self.label = str(root)
        self.owner = str(root.resolve())
        self._places = FolderPlaces(root)

    def available(self) -> str | None:
        if self._root.is_dir():
            return None
        logger.warning("WATCH_DIR %s is not a directory; nothing to watch.", self._root)
        return f"{self._root}: not a directory"

    def scan(self, max_bytes: int, path_filter: PathFilter, *, keep_paths: bool) -> FolderScan:
        return scan_folder(self._root, max_bytes, path_filter, keep_paths=keep_paths)

    def read(self, state: FileState, max_bytes: int) -> bytes:
        return read_regular_file(state.path, max_bytes)

    def present_names(self, *, keep_paths: bool) -> set[str] | None:
        return names_on_disk(self._root, keep_paths=keep_paths)

    def doubts(
        self, files: dict[str, FileState], missing: list[str], *, keep_paths: bool
    ) -> dict[str, str]:
        found = {name: (state.path.parent, state.device) for name, state in files.items()}
        return self._places.doubts(found, missing, keep_paths=keep_paths)

    def finished(self) -> None:
        """Nothing is held open between passes."""


class FolderWatcher(BackgroundLoop):
    """Keeps one workspace's index in step with one folder (the settings it is given
    point at that workspace)."""

    def __init__(
        self,
        settings: AppSettings,
        list_indexed: ListIndexed,
        enqueue: Enqueue,
        delete: Delete,
        job_lookup: JobLookup | None = None,
        clock: Callable[[], float] = time.monotonic,
        *,
        list_owned: ListOwned | None = None,
        source: WatchSource | None = None,
    ) -> None:
        self._source: WatchSource = source or LocalFolder(Path(settings.watch_dir))
        # What the watcher is called in logs and its status: the folder, or s3://...
        self._root = self._source.label
        # The workspace it indexes into, as configured ("" = the default).
        self.workspace = settings.watch_workspace.strip()
        self._list_owned = list_owned
        self._filter = PathFilter(
            glob_patterns(settings.watch_include), glob_patterns(settings.watch_exclude)
        )
        self._interval = float(settings.watch_interval_seconds)
        self._delete_missing = bool(settings.watch_delete_missing)
        self._keep_paths = bool(settings.watch_keep_paths)
        # Seen once, since left out of the scan while still on disk (logged once each).
        self._kept_present: set[str] = set()
        self._max_bytes = int(settings.max_upload_bytes)
        self._max_retries = int(settings.watch_max_retries)
        self._retry_max_seconds = float(settings.watch_retry_max_seconds)
        self._list_indexed = list_indexed
        self._enqueue = enqueue
        self._delete = delete
        self._job_lookup = job_lookup
        self._clock = clock
        # What was last sent for each name (size, mtime): changed files are re-sent once,
        # not on every pass while their job runs.
        self._sent: dict[str, tuple[int, float]] = {}
        # The job each sent file is indexing in, until it finishes: a job that fails
        # puts the file back up for a retry instead of leaving it sent.
        self._pending: dict[str, tuple[tuple[int, float], str]] = {}
        # Files waiting to be tried again after a failure, with backoff.
        self._retry: dict[str, _Retry] = {}
        # Files refused for good (or out of retries), until they change: name -> signature.
        self._gave_up: dict[str, tuple[int, float]] = {}
        # Those of them the file wasn't to blame for: "scan now" tries them again.
        self._not_the_file: set[str] = set()
        # Each file's (size, mtime) in the previous pass: a file is read only once it
        # is the same in two passes in a row, one interval apart.
        self._previous: dict[str, tuple[int, float]] = {}
        # Names this watcher has seen in the folder, or indexed from it in an earlier
        # run (``list_owned``): the only ones it may delete.
        self._seen: set[str] = set()
        self._reported: set[str] = set()
        # Why the last pass held deletions back, if it did: said once when it starts,
        # not every interval for as long as a mount stays dropped.
        self._standing_down: str | None = None
        # Documents kept though their file is gone, and why; those held because too many
        # went at once stay so until their file is back or someone allows it.
        self._held: dict[str, str] = {}
        self._mass_held: set[str] = set()
        # Asked for by ``scan_now``, for the next pass alone.
        self._allowed: set[str] = set()
        self._retry_given_up = False
        self._status_lock = threading.Lock()
        self._status = WatchStatus(str(self._root), None, 0, [], [], [], [])
        super().__init__(
            "docrag-watch",
            self._interval,
            "Watched folder: a scan failed; trying again next interval.",
            logger,
            join_timeout=10,
        )

    def _is_current(self, indexed: dict[str, float | None], name: str, mtime: float) -> bool:
        """Whether the indexed document is this exact version of the file.

        The watcher stamps each document's ``uploaded_at`` with the file's mtime when it
        sends it, so equality — not "uploaded after it was modified" — is the test. The
        old ``uploaded_at >= mtime`` missed a file replaced by an older copy (``cp -p``,
        ``rsync -t`` and restores keep the source's mtime), and was stamped when the job
        ran, not when the file was read.

        So every watched document indexed before this (stamped with the time its job
        ran), every document with no stamp at all, and an upload from the UI that shares
        a name with a file in the folder, are each re-indexed once from the folder copy,
        after which they carry the file's mtime and are current.
        """

        return name in indexed and indexed[name] == mtime

    def scan_once(self) -> dict[str, list[str]]:
        """One pass; what it did, by kind (for the log and the tests)."""

        try:
            return self._pass()
        finally:
            self._source.finished()

    def _pass(self) -> dict[str, list[str]]:
        done: dict[str, list[str]] = {
            "indexed": [],
            "deleted": [],
            "deferred": [],
            "retrying": [],
            "gave_up": [],
        }
        with self._status_lock:
            allowed, self._allowed = self._allowed, set()
            retry_given_up, self._retry_given_up = self._retry_given_up, False
        if retry_given_up:
            for name in self._not_the_file:
                self._gave_up.pop(name, None)
            self._not_the_file.clear()
        unavailable = self._source.available()
        if unavailable is not None:
            self._record_status(0, [unavailable], done)
            return done
        self._check_jobs(done)
        scan = self._source.scan(self._max_bytes, self._filter, keep_paths=self._keep_paths)
        files = scan.files
        if len(self._reported) > _MAX_REPORTED:
            self._reported.clear()  # said again, at worst, rather than kept forever
        for problem in scan.problems:
            if problem not in self._reported:  # once, not every interval
                self._reported.add(problem)
                logger.warning("Watched folder: skipping %s", problem)
        indexed = self._list_indexed()
        previous, self._previous = self._previous, {}
        now = self._clock()
        backlog_full = False
        for name, state in files.items():
            self._seen.add(name)
            signature = (state.size, state.mtime)
            self._previous[name] = signature
            if self._is_current(indexed, name, state.mtime):
                self._retry.pop(name, None)  # indexed after all (a job evicted unseen)
                continue
            if self._sent.get(name) == signature:
                continue
            if self._gave_up.get(name) == signature:
                continue
            retry = self._retry.get(name)
            if retry is not None and retry.signature != signature:
                retry = None  # changed since it failed: a fresh start
                del self._retry[name]
            self._gave_up.pop(name, None)
            if previous.get(name) != signature:
                # New, or changed since the last pass: it may still be being written.
                # Read it next pass if it has stayed the same.
                continue
            if retry is not None and now < retry.next_at:
                done["retrying"].append(name)
                continue
            if backlog_full:
                # Not read just to be refused: a first import of a large folder re-read
                # every waiting file (up to 50 MB each) on every pass.
                done["deferred"].append(name)
                continue
            try:
                content = self._source.read(state, self._max_bytes)
                job_id = self._enqueue(name, content, state.mtime)
            except HTTPException as exc:
                # The backlog is full (503) or the disk nearly is (507, MIN_FREE_BYTES):
                # the rest wait too, and this file is tried again next pass. So does a
                # workspace closed for a moment (being deleted, or a failed delete).
                if exc.status_code in (503, 507) or isinstance(exc, WorkspaceClosingError):
                    backlog_full = True
                    done["deferred"].append(name)
                    continue
                # Refused as it is (a bad name, a conflict): sending it again would be
                # refused again. It is looked at once more when the file changes.
                logger.warning("Watched folder: %s was refused: %s", state.path, exc.detail)
                self._give_up(name, signature, done)
                continue
            except FilenameConflictError as exc:
                logger.warning("Watched folder: %s was refused: %s", state.path, exc)
                self._give_up(name, signature, done)
                continue
            except (OSError, DocumentError) as exc:
                logger.warning("Watched folder: could not read %s: %s", state.path, exc)
                self._schedule_retry(
                    name, signature, str(exc), done, file_at_fault=isinstance(exc, DocumentError)
                )
                if name in self._retry:
                    done["retrying"].append(name)
                continue
            self._sent[name] = signature
            if job_id is not None and self._job_lookup is not None:
                self._pending[name] = (signature, job_id)
            done["indexed"].append(name)
        if self._delete_missing:
            self._seen |= self._owned()
            self._delete_removed(files, indexed, scan.incomplete, allowed, done)
        elif files and not scan.incomplete:
            self._forget_gone(files.keys())
        if any(done[kind] for kind in ("indexed", "deleted", "deferred", "gave_up")):
            logger.info(
                "Watched folder: %d sent for indexing, %d deleted, %d waiting for room, "
                "%d waiting to be retried.",
                len(done["indexed"]),
                len(done["deleted"]),
                len(done["deferred"]),
                len(self._retry),
            )
        self._record_status(len(files), scan.problems, done)
        return done

    def _forget_gone(self, present: Iterable[str]) -> None:
        """Without WATCH_DELETE_MISSING, drop what is kept about files no longer in the
        folder (only deletion pruned it, so a folder of rotating exports grew these
        for good, and ``gave_up`` listed files long gone). A file that comes back is
        new to the watcher, as it would be after a restart."""

        here = set(present)
        # _retry too: a deleted file waiting for its retry was listed as retrying for good.
        for kept in (self._sent, self._gave_up, self._retry):
            for name in [name for name in kept if name not in here]:
                del kept[name]
        self._seen &= here

    def _owned(self) -> set[str]:
        if self._list_owned is None:
            return set()
        try:
            return self._list_owned()
        except Exception:  # noqa: BLE001 - only means fewer deletions this pass
            logger.warning("Watched folder: could not list its documents.", exc_info=True)
            return set()

    def _check_jobs(self, done: dict[str, list[str]]) -> None:
        """Settle the jobs sent in earlier passes: a finished one is done with; a failed
        one (not cancelled — someone asked for that) puts its file up for a retry."""

        if self._job_lookup is None:
            return
        for name, (signature, job_id) in list(self._pending.items()):
            job = self._job_lookup(job_id)
            if job is None:
                # The job store let it go before this pass saw how it ended: counted as
                # a failed attempt, so a file that keeps failing (and whose jobs keep
                # being evicted) still backs off and is given up on. A document that
                # did index is current, which the scan checks first.
                del self._pending[name]
                if self._sent.get(name) == signature:
                    del self._sent[name]
                self._schedule_retry(
                    name, signature, "its job was no longer listed", done, file_at_fault=False
                )
                continue
            if job.state == "done":
                del self._pending[name]
                self._retry.pop(name, None)
            elif job.state == "failed":
                del self._pending[name]
                if job.cancelled:
                    self._retry.pop(name, None)  # nor listed as waiting for a retry
                    continue  # stays sent: not tried again until the file changes
                self._sent.pop(name, None)
                logger.warning("Watched folder: indexing %s failed: %s", name, job.error)
                if job.permanent:
                    # Not retried: only a change to the file can make it index.
                    self._give_up(name, signature, done)
                    continue
                self._schedule_retry(
                    name,
                    signature,
                    job.error or "indexing failed",
                    done,
                    file_at_fault=not job.outage,
                )

    def _schedule_retry(
        self,
        name: str,
        signature: tuple[int, float],
        error: str,
        done: dict[str, list[str]],
        *,
        file_at_fault: bool,
    ) -> None:
        previous = self._retry.get(name)
        attempts = previous.attempts + 1 if previous and previous.signature == signature else 1
        if attempts > self._max_retries:
            self._retry.pop(name, None)
            logger.warning(
                "Watched folder: giving up on %s after %d attempt(s); it is tried again "
                "when it changes.",
                name,
                attempts,
            )
            self._give_up(name, signature, done)
            if not file_at_fault:
                self._not_the_file.add(name)
            return
        delay = doubled_wait(self._interval, attempts - 1, self._retry_max_seconds)
        self._retry[name] = _Retry(signature, attempts, self._clock() + delay, error)

    def _give_up(self, name: str, signature: tuple[int, float], done: dict[str, list[str]]) -> None:
        self._gave_up[name] = signature
        self._not_the_file.discard(name)
        self._retry.pop(name, None)
        done["gave_up"].append(name)
        notify(
            "watch_gave_up",
            f"The folder watcher gave up on '{name}' in {self._root}: it will be tried "
            "again when the file changes (GET /watch lists why).",
        )

    def _record_status(self, files: int, problems: list[str], done: dict[str, list[str]]) -> None:
        now, wall = self._clock(), time.time()
        retrying = [
            WatchRetryStatus(
                name, retry.attempts, wall + max(0.0, retry.next_at - now), retry.error
            )
            for name, retry in sorted(self._retry.items())
        ]
        status = WatchStatus(
            folder=str(self._root),
            last_scan_at=wall,
            files=files,
            problems=list(problems),
            deferred=list(done["deferred"]),
            retrying=retrying,
            gave_up=sorted(self._gave_up),
            held_deletions=sorted(self._held),
            held_reason="; ".join(sorted(set(self._held.values()))) or None,
        )
        with self._status_lock:
            self._status = status
        for state, count in (
            ("seen", status.files),
            ("deferred", len(status.deferred)),
            ("retrying", len(status.retrying)),
            ("gave_up", len(status.gave_up)),
            ("held", len(status.held_deletions)),
        ):
            watch_files.labels(folder=status.folder, state=state).set(count)

    def status(self) -> WatchStatus:
        """The watcher as of its last pass."""

        with self._status_lock:
            return self._status

    def scan_now(
        self, *, allow_deletions: bool = False, names: Collection[str] | None = None
    ) -> None:
        """Run the next pass now rather than at the end of the interval (POST /watch/scan),
        trying again the files given up on for something that wasn't their fault. With
        ``allow_deletions`` that one pass deletes the documents held now: those the status
        shows, so nothing nobody has seen named is deleted; of those only ``names``, when
        given."""

        with self._status_lock:
            self._retry_given_up = True
            if allow_deletions:
                held = set(self._status.held_deletions)
                self._allowed = held if names is None else held & set(names)
        self.wake()

    def _delete_removed(
        self,
        files: dict[str, FileState],
        indexed: dict[str, float | None],
        incomplete: bool,
        allowed: set[str],
        done: dict[str, list[str]],
    ) -> None:
        """Delete the documents of watched files that are gone — unless this pass can't
        tell "gone" from "couldn't see it". ``_seen`` is left alone when it stands down,
        so the next complete pass still deletes what really went."""

        missing = sorted(self._seen - files.keys())
        keep_paths = self._keep_paths
        doubts = self._source.doubts(files, missing, keep_paths=keep_paths)
        if not missing:
            self._standing_down = None
            self._held, self._mass_held = {}, set()
            return
        if incomplete:
            self._stand_down(
                "incomplete",
                "Watched folder: part of %s could not be read; deleting nothing until it can.",
                self._root,
            )
            return
        # Out of the scan isn't off the disk: a file now filtered out (a tightened
        # WATCH_EXCLUDE), over a lowered MAX_UPLOAD_BYTES or swapped for a link is
        # still there, and its document stays.
        present = self._source.present_names(keep_paths=keep_paths)
        if present is None:
            self._stand_down(
                "incomplete",
                "Watched folder: part of %s could not be read; deleting nothing until it can.",
                self._root,
            )
            return
        self._standing_down = None
        gone = [name for name in missing if name in indexed and name not in present]
        if not files:
            # Every watched file gone at once is far more often a network share or bind
            # mount that dropped (leaving an empty mount point) than a real deletion, and
            # acting on it would empty the index. Stays this way while the folder is
            # empty, not just for one pass: a dropped mount stays dropped.
            doubts = dict.fromkeys(gone, "the folder lists no files at all")
        else:
            # Asked again: a share that dropped while the folder was being listed.
            doubts |= self._source.doubts(files, gone, keep_paths=keep_paths)
        self._hold(gone, doubts, allowed)
        for name in missing:
            if name in present:
                if name not in self._kept_present:
                    self._kept_present.add(name)
                    logger.warning(
                        "Watched folder: %s is no longer watched (filtered out, too large, "
                        "not a regular file or past IMAP_SINCE_DAYS) but is still in %s; "
                        "its document is kept.",
                        name,
                        self._root,
                    )
                continue
            self._kept_present.discard(name)
            if name in self._held:
                continue
            if name in indexed:
                try:
                    self._delete(name)
                    done["deleted"].append(name)
                except (DocumentNotFoundError, HTTPException) as exc:
                    logger.warning("Watched folder: could not delete %s: %s", name, exc)
                except Exception:  # noqa: BLE001 - one failed delete must not end the pass
                    # Qdrant unreachable, say: still seen, so the next pass tries again,
                    # and the remaining deletions (and this pass's status) still happen.
                    logger.warning(
                        "Watched folder: could not delete %s; trying again next pass.",
                        name,
                        exc_info=True,
                    )
                    if name in allowed:  # that was the one pass it was allowed in
                        self._held[name] = "deleting them failed"
                        self._mass_held.add(name)
                    continue
            self._seen.discard(name)
            self._sent.pop(name, None)
            self._pending.pop(name, None)
            self._retry.pop(name, None)
            self._gave_up.pop(name, None)

    def _hold(self, gone: list[str], doubts: dict[str, str], allowed: set[str]) -> None:
        """Which documents this pass keeps although their files are gone (``_held``):
        those in ``doubts``, and all of them when most of the folder went at once. Said
        once, when one is held that wasn't."""

        self._mass_held = (self._mass_held & set(gone)) - allowed
        fresh = [n for n in gone if not (n in doubts or n in allowed or n in self._mass_held)]
        if len(fresh) >= MASS_DELETE_DOCUMENTS and 2 * len(fresh) > len(self._seen):
            self._mass_held.update(fresh)
        before = self._held
        self._held = {
            name: doubts.get(name, "more than half of the documents went at once")
            for name in gone
            if name not in allowed and (name in doubts or name in self._mass_held)
        }
        new = sorted(self._held.keys() - before.keys())
        if not new:
            return
        reasons = "; ".join(sorted({self._held[name] for name in new}))
        named = ", ".join(new[:5]) + (", …" if len(new) > 5 else "")
        logger.warning(
            "Watched folder: %d document(s) whose files are gone from %s are kept (%s): %s",
            len(new),
            self._root,
            reasons,
            named,
        )
        notify(
            "watch_deletions_held",
            f"The files of {len(new)} document(s) are gone from {self._root}, and the "
            f"documents are kept: {reasons}. If they were deleted on purpose, run "
            f"`docrag watch --allow-deletions`. {named}",
        )

    def _stand_down(self, reason: str, message: str, *args: object) -> None:
        if self._standing_down != reason:
            self._standing_down = reason
            logger.warning(message, *args)

    def run_pass(self) -> dict[str, list[str]]:
        return self.scan_once()

    def start(self) -> None:
        super().start()
        logger.info("Watching %s every %gs.", self._root, self._interval)
