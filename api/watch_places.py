"""Where a watched folder's files were, to tell a deleted file from a folder that went away.

A network share that drops leaves its mount point behind: an empty folder on the parent's
device. A folder moved to another disk is often left as a symbolic link, which the watcher
doesn't follow. Either way every file below it is out of the listing without having been
deleted, and acting on it would empty that part of the index.
"""

from __future__ import annotations

import os
import stat
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from pathlib import Path


@dataclass(frozen=True)
class _Place:
    directory: Path
    # The folder's own st_dev, not a file's: overlayfs gives a file its layer's.
    device: int
    # The top folder of the filesystem it is on.
    mount: Path


class FolderPlaces:
    """The folder and device each watched file was last seen in."""

    def __init__(self, root: Path) -> None:
        self._root = root
        self._places: dict[str, _Place] = {}

    def doubts(
        self,
        found: Mapping[str, tuple[Path, int | None]],
        missing: Iterable[str],
        *,
        keep_paths: bool,
    ) -> dict[str, str]:
        """Which of ``missing`` may not have been deleted, and why. ``found`` is what the
        pass listed (name -> its folder and that folder's device), remembered for the
        next ones."""

        gone = list(missing)
        mounts: dict[Path, Path] = {}
        places = {name: self._places[name] for name in gone if name in self._places}
        for name, (directory, device) in found.items():
            if device is not None:
                places[name] = _Place(directory, device, _mount_of(directory, mounts))
        self._places = places
        listed = {directory for directory, _ in found.values()}
        empty: str | None | bool = False  # not looked for yet
        reasons: dict[Path, str | None] = {}
        doubtful: dict[str, str] = {}
        for name in gone:
            place = places.get(name)
            if place is not None:
                if place.directory not in reasons:
                    reasons[place.directory] = self._moved(place, listed)
                reason = reasons[place.directory]
            elif keep_paths:
                reason = self._emptied((self._root / name).parent)
            else:
                # Indexed in an earlier run, and only its name is known: it may have
                # been in any folder.
                if empty is False:
                    empty = self._any_empty()
                reason = empty if isinstance(empty, str) else None
            if reason is not None:
                doubtful[name] = reason
        return doubtful

    def _shown(self, path: Path) -> str:
        try:
            shown = path.relative_to(self._root).as_posix()
        except ValueError:
            shown = str(path)
        return os.fsencode("the watched folder" if shown == "." else shown).decode(
            "utf-8", "replace"
        )

    def _nearest(self, directory: Path) -> tuple[Path, str | None]:
        """The nearest folder still there on the way to ``directory``, and why it can't be
        trusted when one on the way is a link now or can't be looked at."""

        nearest = self._root
        steps = directory.relative_to(self._root).parts
        for step in steps:
            below = nearest / step
            try:
                mode = below.lstat().st_mode
            except (FileNotFoundError, NotADirectoryError):
                break
            except OSError as exc:
                return nearest, f"{self._shown(below)} can't be read ({exc.strerror or exc})"
            if stat.S_ISLNK(mode):
                return nearest, f"{self._shown(below)} is a symbolic link now"
            if not stat.S_ISDIR(mode):
                break
            nearest = below
        return nearest, None

    def _moved(self, place: _Place, listed: set[Path]) -> str | None:
        nearest, reason = self._nearest(place.directory)
        if reason is not None:
            return reason
        try:
            device = nearest.stat().st_dev
            if device == place.device:
                return None
            # The share came back under a new number: it is a mount of its own again, and
            # lists files.
            mount = place.mount
            if mount.stat().st_dev == device != mount.parent.stat().st_dev and any(
                folder == mount or mount in folder.parents for folder in listed
            ):
                return None
        except OSError as exc:
            return f"{self._shown(nearest)} can't be read ({exc.strerror or exc})"
        return f"{self._shown(place.directory)} is not on the disk or share it was on"

    def _emptied(self, directory: Path) -> str | None:
        nearest, reason = self._nearest(directory)
        if reason is not None or nearest == self._root:
            return reason
        return self._empty_reason(nearest)

    def _empty_reason(self, directory: Path) -> str | None:
        try:
            with os.scandir(directory) as entries:
                if next(entries, None) is not None:
                    return None
        except OSError as exc:
            return f"{self._shown(directory)} can't be read ({exc.strerror or exc})"
        return f"{self._shown(directory)} is empty, as a share that is not mounted is"

    def _any_empty(self) -> str | None:
        for directory, subdirectories, filenames in os.walk(self._root):
            subdirectories[:] = sorted(d for d in subdirectories if not d.startswith("."))
            if not subdirectories and not filenames and Path(directory) != self._root:
                reason = self._empty_reason(Path(directory))
                if reason is not None:
                    return reason
        return None


def _mount_of(directory: Path, known: dict[Path, Path]) -> Path:
    """The top folder of the filesystem ``directory`` is on (``known``: this pass's)."""

    if directory in known:
        return known[directory]
    parent = directory.parent
    try:
        inside = parent != directory and parent.stat().st_dev == directory.stat().st_dev
    except OSError:
        inside = False
    known[directory] = _mount_of(parent, known) if inside else directory
    return known[directory]
