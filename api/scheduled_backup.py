"""Back the corpus up on a timer (BACKUP_DIR, off by default).

The same zip ``GET /export`` streams — manifest, stored originals, feedback — written
to ``BACKUP_DIR/<workspace>/docrag-<UTC time>.zip`` every BACKUP_INTERVAL_HOURS, for the
default workspace and every other one, keeping the newest BACKUP_KEEP of each. A file is
written under a temporary name and renamed when complete, so a backup cut off by a
restart never looks like one. ``/import`` restores any of them.

A pass checks once an hour whether a workspace's newest backup is older than the
interval, so a restart doesn't add one. It stands aside while a ``/export`` streams
(they share one lock): the next pass catches up.
"""

from __future__ import annotations

import contextlib
import dataclasses
import itertools
import json
import logging
import os
import re
import shlex
import shutil
import signal
import subprocess
import tempfile
import threading
import time
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any, BinaryIO

from api.audit import audit
from api.background import BackgroundLoop
from api.export import build_export
from api.feedback import FeedbackStore
from api.metrics import backup_last_ok, backup_last_success_timestamp
from api.notify import notify
from api.repository import VectorRepository
from api.restore import BackupCheck, DrillReport, verify_backup
from api.settings import AppSettings
from api.storage import free_bytes, low_on_space
from api.workspace_target import WorkspaceTarget
from api.workspaces import storage_label, workspace_of

logger = logging.getLogger(__name__)

BACKUP_CHECK_SECONDS = 3600.0
BACKUP_NAME_RE = re.compile(r"^docrag-\d{8}-\d{6}\.zip$")
# A backup being written; one left behind by a killed process is removed later.
_PART_RE = re.compile(r"^\.docrag-\d{8}-\d{6}\.zip\.part$")


def check_path(backup: Path) -> Path:
    """Where ``backup``'s last check is kept: a hidden file beside it, which neither
    BACKUP_NAME_RE (listing, pruning) nor _PART_RE (abandoned parts) matches."""

    return backup.with_name(f".{backup.name}.check.json")


def save_check(backup: Path, check: BackupCheck) -> None:
    """Keep ``check`` beside ``backup`` so a restart still lists it as checked. Keyed
    on the file's size and mtime: a backup replaced since never reads as checked. A
    failure is logged; it never fails the backup."""

    try:
        stat = backup.stat()
        record = {
            "size": stat.st_size,
            "mtime_ns": stat.st_mtime_ns,
            "check": dataclasses.asdict(check),
        }
        target = check_path(backup)
        partial = target.with_name(target.name + ".tmp")
        with _private_file(partial) as handle:
            handle.write(json.dumps(record).encode("utf-8"))
        partial.replace(target)
    except OSError:
        logger.warning("Could not keep the check of %s.", backup, exc_info=True)


def load_check(backup: Path) -> BackupCheck | None:
    """The kept check of ``backup``, or None (none kept, unreadable, or the file
    changed since it was checked)."""

    try:
        record = json.loads(check_path(backup).read_text(encoding="utf-8"))
        stat = backup.stat()
        if record["size"] != stat.st_size or record["mtime_ns"] != stat.st_mtime_ns:
            return None
        fields = record["check"]
        return BackupCheck(
            documents=int(fields["documents"]),
            originals=int(fields["originals"]),
            originals_missing=int(fields["originals_missing"]),
            versions=int(fields["versions"]),
            feedback=bool(fields["feedback"]),
            problems=[str(problem) for problem in fields["problems"]],
            would_restore=int(fields.get("would_restore", 0)),
            rejected=[str(item) for item in fields.get("rejected", [])],
            # Missing in a record from before drills were kept: not drilled.
            drill_ok=fields.get("drill_ok"),
            copied=fields.get("copied"),
        )
    except (OSError, ValueError, KeyError, TypeError):
        return None


@dataclass(frozen=True)
class BackupStatus:
    """The last backup written or attempted (``GET /health/ready``'s ``last_backup``)."""

    at: float
    workspace: str
    ok: bool
    file: str | None = None
    error: str | None = None
    # Indexed documents the backup holds no original of: a restore can't bring them back.
    originals_missing: int = 0


# A backup holding under half the documents of the one before it is reported as failed
# once the one before held at least this many (fewer: ordinary deletes swing the share).
DROP_ALARM_MIN_DOCUMENTS = 12


# The server's own secrets, kept from BACKUP_COPY_COMMAND. Everything else is passed on:
# a copy tool reads its own credentials (AWS_*, RCLONE_*) from the environment.
_SERVER_SECRETS = frozenset(
    {
        "API_KEY",
        "API_READ_KEY",
        "QDRANT_API_KEY",
        "OPENAI_API_KEY",
        "OPENAI_COMPATIBLE_API_KEY",
        "ANTHROPIC_API_KEY",
        "METRICS_KEY",
        "NOTIFY_URL",
    }
)


# Names that read as a secret of some other tool (HF_TOKEN, a database password): kept
# back too, so a copy wrapper never sees them...
_SECRET_NAME_RE = re.compile(r"(_TOKEN|SECRET|PASSWORD|PASSWD)", re.IGNORECASE)
# ...unless a copy tool reads its own credentials under that name.
_COPY_TOOL_PREFIXES = (
    "AWS_",
    "RCLONE_",
    "AZURE_STORAGE_",
    "GOOGLE_APPLICATION_CREDENTIALS",
    "B2_",
    "RESTIC_",
)


def _copy_environment() -> dict[str, str]:
    # *_API_KEY is never passed, whatever its prefix: GOOGLE_API_KEY and AZURE_API_KEY
    # are LiteLLM provider keys, not a copy tool's.
    return {
        name: value
        for name, value in os.environ.items()
        if name.upper() not in _SERVER_SECRETS
        and not name.upper().endswith("_API_KEY")
        and (name.upper().startswith(_COPY_TOOL_PREFIXES) or not _SECRET_NAME_RE.search(name))
    }


def _private_file(path: Path) -> BinaryIO:
    """``path`` opened for writing (truncated), readable by this user only."""

    descriptor = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    # A file left from before keeps its mode through O_CREAT; set it either way.
    if hasattr(os, "fchmod"):
        try:
            os.fchmod(descriptor, 0o600)
        except OSError:
            pass
    return os.fdopen(descriptor, "wb")


def copy_backup(settings: AppSettings, backup: Path) -> str | None:
    """Run BACKUP_COPY_COMMAND on ``backup`` (its path as the last argument, no shell):
    why the copy failed, or None (done, or no command set)."""

    command = settings.backup_copy_command.strip()
    if not command:
        return None
    try:
        argv = [*shlex.split(command), str(backup)]
    except ValueError as exc:
        return f"BACKUP_COPY_COMMAND can't be read ({exc})"
    # Its own process group, killed whole on a timeout: a wrapper script's children
    # (an rclone under `sh -c`) were left running. Only stderr's tail is read back.
    with tempfile.TemporaryFile() as said_file:
        try:
            process = subprocess.Popen(  # noqa: S603 - the operator's own command, no shell
                argv,
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=said_file,
                start_new_session=True,
                env=_copy_environment(),
            )
        except OSError as exc:
            return f"the copy command could not run ({exc.strerror or exc})"
        try:
            returncode = process.wait(timeout=int(settings.backup_copy_timeout_seconds))
        except subprocess.TimeoutExpired:
            _kill_group(process)
            return (
                "the copy command ran past BACKUP_COPY_TIMEOUT_SECONDS "
                f"({settings.backup_copy_timeout_seconds} s)"
            )
        if returncode != 0:
            said_file.seek(max(0, said_file.seek(0, os.SEEK_END) - 400))
            said = said_file.read().decode("utf-8", "replace").strip()[-200:]
            return f"the copy command failed (exit {returncode})" + (f": {said}" if said else "")
    return None


def _webhook_reason(error: str | None) -> str:
    """What a failed backup tells NOTIFY_URL: the copy command's exit, never what it
    printed (rclone and aws echo bucket paths and signed URLs) nor an exception's text
    (file paths). The whole error is in the server log."""

    if error and error.startswith("the copy command"):
        return error.split(": ", 1)[0] + "; see the server log"
    return "see the server log"


def _kill_group(process: subprocess.Popen[bytes]) -> None:
    try:
        os.killpg(process.pid, signal.SIGKILL)
    except (OSError, AttributeError):  # gone already, or no process groups here
        process.kill()
    try:
        # Bounded: a process stuck in uninterruptible I/O (a hung network mount)
        # ignores SIGKILL until the I/O returns, and held the backup thread with it.
        process.wait(timeout=_KILL_WAIT_SECONDS)
    except subprocess.TimeoutExpired:
        logger.warning("The backup copy (pid %d) didn't exit after SIGKILL.", process.pid)


_KILL_WAIT_SECONDS = 30.0


# Where a deleted workspace's backups are moved (never a workspace name: those can't
# start with a dot).
DELETED_DIRECTORY = ".deleted"


def backups_in(directory: Path) -> list[Path]:
    """The finished backups in ``directory``, oldest first."""

    try:
        return sorted(
            path for path in directory.iterdir() if BACKUP_NAME_RE.fullmatch(path.name) is not None
        )
    except OSError:
        return []


def _modified_at(backups: list[Path]) -> float | None:
    """The newest backup's modification time; None when there is none (or it went
    between the listing and this read)."""

    for path in reversed(backups):
        try:
            return path.stat().st_mtime
        except OSError:
            continue
    return None


class ScheduledBackup(BackgroundLoop):
    """The background loop; ``run_once`` is one pass (tests call it directly)."""

    def __init__(
        self,
        settings: AppSettings,
        repository: VectorRepository,
        targets: Callable[[], Sequence[WorkspaceTarget]],
        feedback_store: FeedbackStore | None,
        export_lock: threading.Lock,
        *,
        clock: Callable[[], float] = time.time,
        interval: float = BACKUP_CHECK_SECONDS,
        drill: Callable[[Path, AppSettings], DrillReport] | None = None,
        own_settings: Callable[[str], Mapping[str, Any]] | None = None,
    ) -> None:
        super().__init__("docrag-backup", interval, "Scheduled backup pass failed.", logger)
        self._root = Path(settings.backup_dir)
        self._every = float(settings.backup_interval_hours) * 3600.0
        self._keep = int(settings.backup_keep)
        self._deleted_max_age = float(settings.backup_deleted_keep_days) * 86400.0
        self._repository = repository
        self._targets = targets
        self._feedback_store = feedback_store
        self._export_lock = export_lock
        self._own_settings = own_settings
        self._clock = clock
        self._part_max_age = float(interval)
        # The newest attempt, and each workspace's own last attempt.
        self.last: BackupStatus | None = None
        self.by_workspace: dict[str, BackupStatus] = {}
        # What those said before a pass that couldn't list the workspaces.
        self._before_unlisted: tuple[BackupStatus | None, BackupStatus | None] | None = None
        # ``by_workspace`` is written on the backup thread and read and pruned on
        # request threads (readiness, a workspace delete).
        self._status_lock = threading.Lock()
        # Workspaces deleted since this pass listed them: neither backed up (its folder
        # recreated after being set aside) nor noted (counted again as failing).
        self._forgotten: set[str] = set()
        # What checking each backup found, by file path (verify_backup); also kept on
        # disk beside it (save_check), which ``check_for`` falls back to.
        self.checks: dict[str, BackupCheck] = {}
        # Workspaces asked to be backed up on the next pass, whatever their newest.
        self._forced: set[str] = set()
        self._forced_lock = threading.Lock()
        # Per workspace, the newest backup whose BACKUP_COPY_COMMAND failed: tried
        # again each pass until it copies (the next backup is a day away).
        self._uncopied: dict[str, Path] = {}
        self._copies = bool(settings.backup_copy_command.strip())
        # Written backups whose attempt isn't noted yet (the drill comes first).
        self._unfinished: dict[Path, tuple[BackupStatus, BackupCheck]] = {}
        # BACKUP_DRILL_SAMPLE's drill of a backup just written (main.py supplies it).
        self._drill = drill

    def request_now(self, settings: AppSettings) -> None:
        """Back ``settings``' workspace up on a pass started now (POST /backups/run)."""

        with self._forced_lock:
            self._forced.add(storage_label(workspace_of(settings)))
        self.wake()

    def record_check(self, backup: Path, check: BackupCheck) -> None:
        """Remember what checking ``backup`` found, here and beside the file."""

        self.checks[str(backup)] = check
        save_check(backup, check)

    def check_for(self, backup: Path) -> BackupCheck | None:
        """The last check of ``backup``: this process's, else the one kept on disk
        (a restart forgot the first)."""

        check = self.checks.get(str(backup))
        if check is None:
            check = load_check(backup)
            if check is not None:
                self.checks[str(backup)] = check
        return check

    def failing(self) -> list[str]:
        """The workspaces whose last backup attempt failed: one failing every pass
        would hide behind another's success in ``last``."""

        with self._status_lock:
            statuses = list(self.by_workspace.items())
        return sorted(name for name, status in statuses if not status.ok)

    def _note(self, status: BackupStatus) -> None:
        with self._status_lock:
            if status.workspace in self._forgotten:
                return
            self.last = status
            self.by_workspace[status.workspace] = status
        if not status.ok:
            notify(
                "backup_failed",
                f"The scheduled backup of workspace '{status.workspace}' failed: "
                f"{_webhook_reason(status.error)}",
            )
        backup_last_ok.labels(workspace=status.workspace).set(1 if status.ok else 0)
        if status.ok:
            backup_last_success_timestamp.labels(workspace=status.workspace).set(status.at)

    def run_pass(self) -> list[Path]:
        return self.run_once()

    def run_once(self) -> list[Path]:
        """Back up each workspace whose newest backup is older than the interval; the
        files written."""

        written: list[Path] = []
        self._prune_deleted()
        try:
            targets = list(self._targets())
        except Exception as exc:  # noqa: BLE001 - Qdrant down: no workspace could be listed
            # Recorded, so readiness and the backup alert see a pass that backed up
            # nothing (it used to fail before any status was noted).
            logger.warning("Could not list the workspaces to back up.", exc_info=True)
            with self._status_lock:
                if self._before_unlisted is None:
                    self._before_unlisted = (self.last, self.by_workspace.get("default"))
            self._note(BackupStatus(self._clock(), "default", False, error=str(exc)[:200]))
            return written
        self._listed_again()
        with self._status_lock:
            # Listed now, so it exists (again: a workspace created under a deleted name).
            self._forgotten -= {storage_label(workspace_of(t.settings)) for t in targets}
        for target in targets:
            name = storage_label(workspace_of(target.settings))
            with self._status_lock:
                if name in self._forgotten:
                    continue  # deleted since the list was read
            directory = self._root / name
            self._remove_abandoned_parts(directory)
            with self._forced_lock:
                forced = name in self._forced
            newest = _modified_at(backups_in(directory))
            if not forced and newest is not None and self._clock() - newest < self._every:
                # Not due: the newest backup on disk is the last success (after a
                # restart the gauge had none until the next write, a day away, and
                # the staleness alert had no series to judge).
                if name not in self.by_workspace:
                    self._seed_status(directory, name)
                self._retry_copy(target, name)
                continue
            if not self._export_lock.acquire(blocking=False):
                logger.info("A /export is running; backing up %r next pass.", name)
                return written
            with self._forced_lock:
                self._forced.discard(name)
            try:
                written.append(self._write(target, directory, name))
            except Exception as exc:  # noqa: BLE001 - one workspace's failure is reported
                logger.exception("Could not back up workspace %r.", name)
                self._note(BackupStatus(self._clock(), name, False, error=str(exc)[:200]))
            finally:
                self._export_lock.release()
            # Off the export lock: a drill or a copy may take minutes, and /export
            # and the other workspaces' backups would wait on it.
            if written and written[-1].parent == directory:
                self._finish(target, name, written[-1])
                self._copy(target, name, written[-1])
            self._prune(directory)
        return written

    def _listed_again(self) -> None:
        """Put back the status a failed listing replaced: nothing is wrong with the
        backups, and the next one, which would clear it, may be a day away."""

        with self._status_lock:
            if self._before_unlisted is None:
                return
            (last, own), self._before_unlisted = self._before_unlisted, None
            self.last = last
            if own is None:
                self.by_workspace.pop("default", None)
            else:
                self.by_workspace["default"] = own
        backup_last_ok.labels(workspace="default").set(1 if own is None or own.ok else 0)

    def _seed_status(self, directory: Path, name: str) -> None:
        """After a restart: when the newest good backup was written, and the failed
        check of the newest one, if it failed. Not through ``_note``, which would send
        the notification again at every restart."""

        backups = backups_in(directory)
        checks = {backup: self.check_for(backup) for backup in backups}
        good = [b for b in backups if (check := checks[b]) is None or check.restorable]
        written = _modified_at(good)
        if written is not None:
            backup_last_success_timestamp.labels(workspace=name).set(written)
        newest = checks[backups[-1]] if backups else None
        if newest is None:
            return
        if not newest.restorable:
            error = newest.problems[0][:200] if newest.problems else "its restore drill failed"
        elif newest.copied is False and self._copies:
            self._uncopied[name] = backups[-1]  # tried again by _retry_copy
            error = "it has not been copied (BACKUP_COPY_COMMAND)"
        else:
            return
        status = BackupStatus(
            _modified_at(backups) or self._clock(), name, False, backups[-1].name, error
        )
        with self._status_lock:
            if name in self._forgotten:
                return
            self.by_workspace[name] = status
            self.last = self.last or status
        backup_last_ok.labels(workspace=name).set(0)

    def _copy(self, target: WorkspaceTarget, name: str, backup: Path) -> None:
        """BACKUP_COPY_COMMAND on a backup just written that checked out; a failed copy
        turns this workspace's status into a failure."""

        status = self.by_workspace.get(name)
        if status is None or not status.ok or status.file != backup.name:
            return
        if self._copies:
            # Before it runs: a server stopped part way copies it after the restart.
            self._keep_copied(backup, False)
        failed = copy_backup(target.settings, backup)
        if failed is not None:
            logger.warning("The backup %s: %s", backup, failed)
            self._uncopied[name] = backup
            self._note(dataclasses.replace(status, at=self._clock(), ok=False, error=failed))
        else:
            self._uncopied.pop(name, None)
            if self._copies:
                self._keep_copied(backup, True)

    def _keep_copied(self, backup: Path, copied: bool) -> None:
        check = self.check_for(backup)
        if check is not None:
            self.record_check(backup, dataclasses.replace(check, copied=copied))

    def _retry_copy(self, target: WorkspaceTarget, name: str) -> None:
        """The copy of this workspace's newest backup again, when it failed: a passing
        network blip left the backup uncopied (and readiness failed) until the next
        backup, BACKUP_INTERVAL_HOURS later."""

        backup = self._uncopied.get(name)
        if backup is None:
            return
        newest = backups_in(backup.parent)
        if not backup.exists() or not newest or newest[-1] != backup:
            self._uncopied.pop(name, None)  # pruned, or a newer one replaced it
            return
        failed = copy_backup(target.settings, backup)
        status = self.by_workspace.get(name)
        if failed is not None:
            # Logged only: the failure was reported (and notified) when it first
            # happened, and the status still says it.
            logger.warning("The backup %s (copy retried): %s", backup, failed)
            return
        self._uncopied.pop(name, None)
        self._keep_copied(backup, True)
        logger.info("The backup %s was copied on a retry.", backup)
        if status is not None and status.file == backup.name:
            self._note(dataclasses.replace(status, at=self._clock(), ok=True, error=None))

    def _write(self, target: WorkspaceTarget, directory: Path, name: str) -> Path:
        directory.mkdir(parents=True, exist_ok=True)
        low = low_on_space(target.settings, directory)
        if low is not None:
            raise OSError(low)
        short = self._no_room(target, directory)
        if short is not None:
            raise OSError(short)
        # What is indexed now: a listing cached from before a wiped collection showed
        # its documents still there, and the backup (and its drop check) believed it.
        self._repository.forget_listing(target.settings)
        at = self._clock()
        stamp = time.strftime("%Y%m%d-%H%M%S", time.gmtime(at))
        # Two runs in one second (a forced run twice) replaced the first backup, maybe
        # a good one with a bad one: the next free second instead, which keeps the
        # name's form and the oldest-first order.
        while (directory / f"docrag-{stamp}.zip").exists():
            at += 1
            stamp = time.strftime("%Y%m%d-%H%M%S", time.gmtime(at))
        final = directory / f"docrag-{stamp}.zip"
        partial = directory / f".docrag-{stamp}.zip.part"
        # With every document's kept earlier versions: a backup restores history too.
        stream = build_export(
            target.settings,
            self._repository,
            target.raw_store,
            self._feedback_store,
            include_versions=True,
            own_settings=self._own_settings,
        )
        try:
            # Owner-only: a backup holds the whole corpus, as kept originals do.
            with _private_file(partial) as handle:
                for block in stream:
                    handle.write(block)
                handle.flush()
                os.fsync(handle.fileno())
            partial.replace(final)
        except BaseException:
            stream.close()
            partial.unlink(missing_ok=True)
            raise
        audit(
            "corpus.export",
            workspace=workspace_of(target.settings),
            scheduled=True,
            file=final.name,
            originals_missing=stream.originals_missing,
        )
        logger.info("Backed up workspace %r to %s.", name, final)
        # Read back as a restore would: a backup that can't be is a failure now, not
        # when it is needed.
        with final.open("rb") as written:
            check = verify_backup(written, int(target.settings.max_upload_bytes), stored=True)
        self.record_check(final, check)
        if not check.ok:
            logger.warning("The backup %s did not check out: %s", final, "; ".join(check.problems))
        drop = self._document_drop(directory, final, check)
        if drop is not None:
            logger.warning("The backup %s: %s", final, drop)
        self._unfinished[final] = (
            BackupStatus(
                self._clock(),
                name,
                check.ok and drop is None,
                file=final.name,
                error=(check.problems[0][:200] if not check.ok else drop),
                originals_missing=stream.originals_missing,
            ),
            check,
        )
        return final

    def _no_room(self, target: WorkspaceTarget, directory: Path) -> str | None:
        """Why the next backup won't fit, or None: one that didn't filled the disk for
        everything else, then tried again every pass. Judged by the originals' size, or by
        the backup before it (originals compress) with a quarter to spare."""

        free = free_bytes(directory)
        if free is None or target.raw_store is None:
            return None
        store = target.raw_store
        needed = sum(
            (store.size(name) or 0) + sum(version.size for version in store.versions(name))
            for name in store.stored_names()
        )
        earlier = backups_in(directory)
        if earlier:
            with contextlib.suppress(OSError):
                needed = min(needed, earlier[-1].stat().st_size * 5 // 4)
        room = free - int(target.settings.min_free_bytes)
        if room >= needed:
            return None
        return (
            f"the backup needs about {needed / 1e6:,.0f} MB and {max(room, 0) / 1e6:,.0f} MB "
            f"can be used in {directory}"
        )

    def _finish(self, target: WorkspaceTarget, name: str, backup: Path) -> None:
        """Drill a backup that otherwise checked out, then note how this attempt went.
        What the drill found is kept with the backup's check: pruning keeps the newest
        backup that passed, and one that failed its drill is not that."""

        pending = self._unfinished.pop(backup, None)
        if pending is None:
            return
        status, check = pending
        if status.ok:
            drilled, problem = self._drill_problem(backup, target.settings)
            if drilled:
                self.record_check(backup, dataclasses.replace(check, drill_ok=problem is None))
            if problem is not None:
                logger.warning("The backup %s: %s", backup, problem)
                status = dataclasses.replace(status, ok=False, error=problem)
        self._note(dataclasses.replace(status, at=self._clock()))

    def _drill_problem(self, backup: Path, settings: AppSettings) -> tuple[bool, str | None]:
        """BACKUP_DRILL_SAMPLE originals of ``backup`` parsed as a restore would:
        whether one was run, and why they don't make documents (or None)."""

        sample = int(settings.backup_drill_sample)
        if self._drill is None or sample <= 0:
            return False, None
        try:
            report = self._drill(backup, settings)
        except Exception as exc:  # noqa: BLE001 - reported as the backup's failure
            logger.warning("The restore drill of %s failed.", backup, exc_info=True)
            return True, f"restore drill failed: {str(exc)[:160]}"
        if report.problems:
            return True, f"restore drill: {report.problems[0][:160]}"
        failures = [document for document in report.documents if not document.ok]
        if not failures:
            return True, None
        first = failures[0]
        return True, (
            f"restore drill: {len(failures)} of {len(report.documents)} sampled originals "
            f"don't make documents ({first.filename}: {(first.error or '')[:120]})"
        )

    def _remove_abandoned_parts(self, directory: Path) -> None:
        """Remove partial backups a killed process left (its ``except`` never ran):
        they never match a backup's name, so pruning never removed them. Only ones
        older than a check interval — a younger one may still be being written."""

        try:
            parts = [path for path in directory.iterdir() if _PART_RE.fullmatch(path.name)]
        except OSError:
            return
        for part in parts:
            try:
                if self._clock() - part.stat().st_mtime >= self._part_max_age:
                    part.unlink()
                    logger.info("Removed the unfinished backup %s.", part)
            except OSError:
                continue

    def _prune_deleted(self) -> None:
        """Remove the set-aside backups of deleted workspaces older than
        BACKUP_DELETED_KEEP_DAYS (0: never). A workspace is deleted to be rid of its
        documents; its backups otherwise stayed on disk for good."""

        if self._deleted_max_age <= 0:
            return
        aside = self._root / DELETED_DIRECTORY
        try:
            folders = [path for path in aside.iterdir() if path.is_dir()]
        except OSError:
            return
        for folder in folders:
            try:
                if self._clock() - folder.stat().st_mtime < self._deleted_max_age:
                    continue
                shutil.rmtree(folder)
                logger.info("Removed the backups of a deleted workspace: %s.", folder)
            except OSError:
                logger.warning("Could not remove %s.", folder, exc_info=True)

    def forget_workspace(self, name: str) -> None:
        """A deleted workspace: its last attempt no longer counts as failing (readiness),
        and its backups are set aside — kept (BACKUP_DIR/.deleted/<name>-<time>), but no
        longer where a workspace created later under the same name would list them,
        restore the old one's documents from them, or count them as its own latest."""

        with self._status_lock:
            self.by_workspace.pop(storage_label(name), None)
            self._forgotten.add(storage_label(name))
        directory = self._root / storage_label(name)
        if not directory.is_dir():
            return
        stamp = time.strftime("%Y%m%d-%H%M%S", time.gmtime(self._clock()))
        aside = self._root / DELETED_DIRECTORY
        try:
            aside.mkdir(parents=True, exist_ok=True)
            moved = aside / f"{storage_label(name)}-{stamp}"
            directory.rename(moved)
            # Aged from now (BACKUP_DELETED_KEEP_DAYS): a rename keeps the folder's
            # last write time, which may be long past.
            os.utime(moved)
        except OSError:
            logger.warning(
                "Could not set aside the backups of deleted workspace %r (%s).",
                name,
                directory,
                exc_info=True,
            )

    def _document_drop(self, directory: Path, final: Path, check: BackupCheck) -> str | None:
        """Why this backup is suspect next to the one before it: it holds no documents
        where that one held some, or under half of a dozen or more (a lost index, a
        mass delete) — reported once, as a failed backup, so it is seen before pruning
        would leave only backups like it."""

        earlier = [b for b in backups_in(directory) if b != final]
        previous = self.check_for(earlier[-1]) if earlier else None
        # What a restore could bring back: documents with their original.
        before = previous.originals if previous is not None else 0
        now = check.originals
        if before == 0:
            return None
        if now == 0 or (before >= DROP_ALARM_MIN_DOCUMENTS and now * 2 < before):
            return (
                f"it holds {now} documents with their originals where the backup before "
                f"it held {before}: check that the index and originals weren't lost "
                "(docrag doctor) before older backups are pruned"
            )
        return None

    def _before_a_drop(self, backups: Sequence[Path]) -> Path | None:
        """The last backup before the documents fell to under half (``_document_drop``)
        and stayed there: the drop is reported once, and BACKUP_KEEP later backups, a week
        of them, had pushed out the only one with the rest of the documents."""

        counted = [
            (backup, check.originals)
            for backup in backups
            if (check := self.check_for(backup)) and check.restorable
        ]
        kept: tuple[Path, int] | None = None
        for index, ((backup, before), (_, after)) in enumerate(itertools.pairwise(counted)):
            back = any(later * 2 >= before for _, later in counted[index + 1 :])
            if before >= DROP_ALARM_MIN_DOCUMENTS and after * 2 < before and not back:
                if kept is None or before >= kept[1]:
                    kept = (backup, before)
        return None if kept is None else kept[0]

    def _prune(self, directory: Path) -> None:
        backups = backups_in(directory)
        doomed = backups[: -self._keep]
        # The newest backup that passed its check stays, even past BACKUP_KEEP: with a
        # small keep, failed ones would otherwise push out the last one worth restoring.
        good = next(
            (b for b in reversed(backups) if (check := self.check_for(b)) and check.restorable),
            None,
        )
        # So does the newest that held any document: backups taken after the index was
        # lost hold none, and pruning by count alone would remove the last full one.
        holding = next(
            (
                b
                for b in reversed(backups)
                if (check := self.check_for(b)) and check.restorable and check.originals > 0
            ),
            None,
        )
        full = self._before_a_drop(backups)
        for old in doomed:
            if old in (good, holding, full):
                continue
            try:
                old.unlink()
            except OSError:
                logger.warning("Could not remove the old backup %s.", old, exc_info=True)
                continue
            self.checks.pop(str(old), None)
            check_path(old).unlink(missing_ok=True)
