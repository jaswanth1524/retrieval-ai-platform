"""Startup check that every enabled on-disk store can actually be written."""

from __future__ import annotations

import os
import shutil
import tempfile
from pathlib import Path

from fastapi import HTTPException

from api.settings import AppSettings


class StorageNotWritableError(RuntimeError):
    """An enabled store's directory can't be written by this process."""


def enabled_store_directories(settings: AppSettings) -> list[tuple[str, Path]]:
    """The directory each enabled store writes to, named by the setting that sets it."""

    directories: list[tuple[str, Path]] = []
    if settings.raw_document_dir:
        directories.append(("RAW_DOCUMENT_DIR", Path(settings.raw_document_dir)))
    if settings.job_store_backend == "sqlite":
        directories.append(("JOB_STORE_PATH", Path(settings.job_store_path).parent))
    if settings.feedback_enabled:
        directories.append(("FEEDBACK_STORE_PATH", Path(settings.feedback_store_path).parent))
    if settings.query_log_enabled:
        directories.append(("QUERY_LOG_PATH", Path(settings.query_log_path).parent))
    if settings.url_refresh_interval_minutes and settings.url_refresh_state_path:
        directories.append(("URL_REFRESH_STATE_PATH", Path(settings.url_refresh_state_path).parent))
    if settings.backup_dir:
        directories.append(("BACKUP_DIR", Path(settings.backup_dir)))
    if settings.import_spool_dir:
        directories.append(("IMPORT_SPOOL_DIR", Path(settings.import_spool_dir)))
    if settings.chat_history_enabled:
        directories.append(("CHAT_HISTORY_PATH", Path(settings.chat_history_path).parent))
    if settings.scheduled_questions_enabled:
        directories.append(
            ("SCHEDULED_QUESTIONS_PATH", Path(settings.scheduled_questions_path).parent)
        )
    if settings.register_store_path:
        directories.append(("REGISTER_STORE_PATH", Path(settings.register_store_path).parent))
    if settings.shares_enabled:
        directories.append(("SHARE_STORE_PATH", Path(settings.share_store_path).parent))
    if settings.audit_log_path:
        directories.append(("AUDIT_LOG_PATH", Path(settings.audit_log_path).parent))
    if settings.workspace_settings_path:
        directories.append(
            ("WORKSPACE_SETTINGS_PATH", Path(settings.workspace_settings_path).parent)
        )
    if settings.glossary_path:
        directories.append(("GLOSSARY_PATH", Path(settings.glossary_path).parent))
    if settings.trace_enabled and settings.trace_store_path:
        directories.append(("TRACE_STORE_PATH", Path(settings.trace_store_path).parent))
    return directories


def check_writable_storage(settings: AppSettings) -> None:
    """Fail startup, naming the setting, when an enabled store can't write its directory.

    The stores are created on first use, so on the read-only container filesystem an
    operator who turned one on without mounting a volume found out from a 500 on the
    first upload or rating. Stores that are off are not checked.
    """

    for name, directory in enabled_store_directories(settings):
        try:
            directory.mkdir(parents=True, exist_ok=True)
            with tempfile.NamedTemporaryFile(dir=directory, prefix=".docrag-write-check-"):
                pass
        except OSError as exc:
            raise StorageNotWritableError(
                f"{name} needs a writable directory, and {directory} is not "
                f"({exc.strerror or exc}). In Docker, keep it under /app/data (the "
                "docrag_data volume in docker-compose.yml)."
            ) from exc


def free_bytes(directory: str | Path) -> int | None:
    """Free space on the filesystem holding ``directory`` (or its nearest existing
    parent); None when it can't be read."""

    path = Path(directory)
    for candidate in (path, *path.parents):
        try:
            return shutil.disk_usage(candidate).free
        except FileNotFoundError:
            continue
        except OSError:
            return None
    return None


_MOUNTS = Path("/proc/self/mounts")
# (limit, usage, stat, the stat line counting reclaimable file cache): cgroup v2, v1.
_CGROUP_MEMORY = (
    (
        Path("/sys/fs/cgroup/memory.max"),
        Path("/sys/fs/cgroup/memory.current"),
        Path("/sys/fs/cgroup/memory.stat"),
        "inactive_file",
    ),
    (
        Path("/sys/fs/cgroup/memory/memory.limit_in_bytes"),
        Path("/sys/fs/cgroup/memory/memory.usage_in_bytes"),
        Path("/sys/fs/cgroup/memory/memory.stat"),
        "total_inactive_file",
    ),
)


def _is_tmpfs(directory: str | Path, mounts: Path = _MOUNTS) -> bool:
    """Whether ``directory`` is on a tmpfs (Linux; False wherever mounts can't be read)."""

    try:
        lines = mounts.read_text(encoding="utf-8").splitlines()
    except OSError:
        return False
    target = os.path.abspath(directory)
    best, best_type = "", ""
    for line in lines:
        fields = line.split()
        if len(fields) < 3:
            continue
        point = fields[1].replace("\\040", " ")
        inside = target == point or target.startswith(point.rstrip("/") + "/")
        if inside and len(point) >= len(best):
            best, best_type = point, fields[2]
    return best_type == "tmpfs"


def _reclaimable(stat_path: Path, line: str) -> int:
    """The cgroup's inactive file cache (the kernel drops it before an OOM kill), or 0
    when it can't be read."""

    try:
        for row in stat_path.read_text(encoding="utf-8").splitlines():
            name, _, value = row.partition(" ")
            if name == line and value.strip().isdigit():
                return int(value)
    except OSError:
        pass
    return 0


def _memory_room(
    cgroup: tuple[tuple[Path, Path, Path, str], ...] = _CGROUP_MEMORY,
) -> int | None:
    """What the container's memory limit has left, or None without a limit. Usage
    counts the page cache (read documents, mapped model files): its reclaimable part
    is room too, or an upload that fits was refused once indexing had filled the cache."""

    for limit_path, usage_path, stat_path, line in cgroup:
        try:
            limit = limit_path.read_text(encoding="utf-8").strip()
            usage = usage_path.read_text(encoding="utf-8").strip()
        except OSError:
            continue
        if limit.isdigit() and usage.isdigit() and int(limit) < 1 << 60:
            used = max(0, int(usage) - _reclaimable(stat_path, line))
            return max(0, int(limit) - used)
    return None


def receiving_room(directory: str | Path) -> int | None:
    """How much can be written to ``directory``: its free space, and — on a tmpfs,
    which is memory counted against the container's limit — no more than that limit has
    left (a tmpfs sized past the limit got the container killed, exit 137, instead of a
    507). None when neither can be read."""

    free = free_bytes(directory)
    if not _is_tmpfs(directory):
        return free
    room = _memory_room()
    if room is None:
        return free
    return room if free is None else min(free, room)


def low_on_space(settings: AppSettings, directory: str | Path | None) -> str | None:
    """Why nothing more should be written to ``directory`` (MIN_FREE_BYTES), or None:
    the guard is off, the directory isn't used, or there is room."""

    floor = int(settings.min_free_bytes)
    if floor <= 0 or not directory:
        return None
    free = free_bytes(directory)
    if free is None or free >= floor:
        return None
    return (
        f"Only {free // (1024 * 1024)} MB are free where {directory} is kept, and "
        f"MIN_FREE_BYTES keeps {floor // (1024 * 1024)} MB clear. Free some space, then "
        "try again."
    )


def require_import_room(settings: AppSettings, *, sitemap: bool = False) -> None:
    """A 429 when MAX_WAITING_IMPORTS background imports already wait their turn, before
    another's file is copied (each keeps a spooled copy until it runs). ``sitemap``:
    counts the sitemap imports waiting instead (each holds its page list and a copy of
    the index's names)."""

    from api.imports import waiting_imports
    from api.sitemap import waiting_page_imports

    limit = int(settings.max_waiting_imports)
    waiting = waiting_page_imports() if sitemap else waiting_imports()
    if limit and waiting >= limit:
        raise HTTPException(
            status_code=429,
            detail=(
                f"{limit} background imports are already waiting; try again once one "
                "has started (GET /documents/imports)."
            ),
            headers={"Retry-After": "30"},
        )


def require_free_space(settings: AppSettings, directory: str | Path | None) -> None:
    """A 507 before anything is written to a nearly full disk (MIN_FREE_BYTES): a disk
    that fills mid-write costs a half-written backup or an original that can't be kept."""

    reason = low_on_space(settings, directory)
    if reason is not None:
        raise HTTPException(status_code=507, detail=reason)
