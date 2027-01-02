"""Watched folders: which missing files are taken for deleted ones, and which documents
are kept until someone says so (api/watch.py, api/watch_places.py)."""

from __future__ import annotations

import os
import random
import shutil
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

from api.watch import FolderWatcher, WatchStatus
from tests.routes_http.support import keyed_client, make_settings
from tests.test_watch import Clock, JobRecorder, Recorder, retrying_watcher, write

FULL = {"X-API-Key": "full-key"}


class Mounts:
    """Folders that are on a device of their own, as ``os.stat`` reports it."""

    def __init__(self) -> None:
        self.devices: dict[Path, int] = {}


@pytest.fixture
def mounts(monkeypatch: pytest.MonkeyPatch) -> Iterator[Mounts]:
    table = Mounts()
    real = os.stat

    def stat(path: Any, *args: Any, **kwargs: Any) -> os.stat_result:
        info = real(path, *args, **kwargs)
        where = Path(path) if isinstance(path, str | Path) else None
        for mount, device in table.devices.items():
            if where is not None and (where == mount or mount in where.parents):
                values = list(info)
                values[2] = device
                extra = {"st_mtime": info.st_mtime, "st_atime": info.st_atime}
                return os.stat_result(values, extra)
        return info

    monkeypatch.setattr(os, "stat", stat)
    yield table


@pytest.fixture
def notices(monkeypatch: pytest.MonkeyPatch) -> list[tuple[str, str]]:
    sent: list[tuple[str, str]] = []
    monkeypatch.setattr("api.watch.notify", lambda event, text: sent.append((event, text)))
    return sent


def _watch(root: Path, recorder: Recorder, *, owned: bool = False, **extra: Any) -> FolderWatcher:
    settings = make_settings(watch_dir=str(root), watch_delete_missing=True, **extra)
    return FolderWatcher(
        settings,
        lambda: dict(recorder.indexed),
        recorder.enqueue,
        recorder.delete,
        list_owned=(lambda: set(recorder.indexed)) if owned else None,
    )


def _settled(root: Path, recorder: Recorder, **extra: Any) -> FolderWatcher:
    folder = _watch(root, recorder, **extra)
    folder.scan_once()
    folder.scan_once()
    return folder


@pytest.mark.parametrize("keep_paths", [True, False])
def test_a_share_that_dropped_keeps_its_documents(
    tmp_path: Path, mounts: Mounts, notices: list[tuple[str, str]], keep_paths: bool
) -> None:
    share = tmp_path / "share"
    write(tmp_path / "local.txt", "L")
    write(share / "a.txt", "A")
    write(share / "deep" / "b.txt", "B")
    mounts.devices[share] = 991
    recorder = Recorder()
    folder = _settled(tmp_path, recorder, watch_keep_paths=keep_paths)
    names = {"share/a.txt", "share/deep/b.txt"} if keep_paths else {"a.txt", "b.txt"}
    assert names <= recorder.indexed.keys()

    # The mount point stays, empty, on the parent's device.
    away = tmp_path / ".away"
    share.rename(away)
    share.mkdir()
    del mounts.devices[share]
    for _ in range(3):
        assert folder.scan_once()["deleted"] == []
    status = folder.status()
    assert set(status.held_deletions) == names and "share" in (status.held_reason or "")
    assert [event for event, _ in notices] == ["watch_deletions_held"]  # once

    # Back, under another device number and without one file: only that one was deleted.
    share.rmdir()
    away.rename(share)
    (share / "a.txt").unlink()
    mounts.devices[share] = 1234
    assert folder.scan_once()["deleted"] == [min(names)]
    assert folder.status().held_deletions == [] and folder.status().held_reason is None


def test_a_mount_point_that_vanished_and_a_linked_folder_keep_their_documents(
    tmp_path: Path, mounts: Mounts
) -> None:
    write(tmp_path / "local.txt", "L")
    write(tmp_path / "share" / "a.txt", "A")
    write(tmp_path / "moved" / "b.txt", "B")
    mounts.devices[tmp_path / "share"] = 991
    recorder = Recorder()
    folder = _settled(tmp_path, recorder)
    shutil.rmtree(tmp_path / "share")
    elsewhere = tmp_path / ".bigger-disk"
    (tmp_path / "moved").rename(elsewhere)
    (tmp_path / "moved").symlink_to(elsewhere, target_is_directory=True)
    assert folder.scan_once()["deleted"] == []
    assert folder.status().held_deletions == ["a.txt", "b.txt"]
    assert "symbolic link" in (folder.status().held_reason or "")


@pytest.mark.parametrize("keep_paths", [True, False])
def test_ordinary_deletions_still_happen(
    tmp_path: Path, notices: list[tuple[str, str]], keep_paths: bool
) -> None:
    write(tmp_path / "local.txt", "L")
    write(tmp_path / "sub" / "last.txt", "A")
    write(tmp_path / "gone" / "deep" / "b.txt", "B")
    recorder = Recorder()
    folder = _settled(tmp_path, recorder, watch_keep_paths=keep_paths)
    (tmp_path / "sub" / "last.txt").unlink()  # the folder stays, empty
    shutil.rmtree(tmp_path / "gone")
    assert len(folder.scan_once()["deleted"]) == 2
    assert list(recorder.indexed) == ["local.txt"] and notices == []


@pytest.mark.parametrize("keep_paths", [True, False])
def test_after_a_restart_an_empty_folder_may_be_a_share_that_is_not_mounted(
    tmp_path: Path, keep_paths: bool
) -> None:
    write(tmp_path / "local.txt", "L", mtime=5)
    (tmp_path / "share").mkdir()
    write(tmp_path / "used" / "c.txt", "C", mtime=5)
    names = ["share/a.txt", "used/b.txt"] if keep_paths else ["a.txt", "b.txt"]
    recorder = Recorder({"local.txt": 5.0, "used/c.txt" if keep_paths else "c.txt": 5.0})
    recorder.indexed |= dict.fromkeys(names, 1.0)
    folder = _watch(tmp_path, recorder, owned=True, watch_keep_paths=keep_paths)
    for _ in range(2):
        folder.scan_once()
    # With paths kept, the file that was in the folder still in use was deleted.
    assert folder.status().held_deletions == (names[:1] if keep_paths else names)
    assert "share is empty" in (folder.status().held_reason or "")

    write(tmp_path / "share" / "other.txt", "O")  # mounted after all: a.txt isn't in it
    folder.scan_once()
    assert folder.status().held_deletions == []
    assert not set(names) & recorder.indexed.keys()


def test_most_of_the_folder_gone_at_once_waits_for_a_yes(
    tmp_path: Path, notices: list[tuple[str, str]]
) -> None:
    for number in range(20):
        write(tmp_path / f"{number:02}.txt", str(number))
    recorder = Recorder()
    folder = _settled(tmp_path, recorder)
    for number in range(11):
        (tmp_path / f"{number:02}.txt").unlink()
    folder.scan_once()
    # One more, on its own, is an ordinary deletion.
    (tmp_path / "19.txt").unlink()
    assert folder.scan_once()["deleted"] == ["19.txt"]
    held = [f"{number:02}.txt" for number in range(11)]
    assert folder.status().held_deletions == held and len(notices) == 1

    # Allowed: what is held now, not what goes missing meanwhile; the one back stays.
    folder.scan_now(allow_deletions=True)
    write(tmp_path / "00.txt", "back")
    assert folder.scan_once()["deleted"] == held[1:]
    assert folder.status().held_deletions == [] and "00.txt" in recorder.indexed


def test_permission_lasts_one_pass_and_covers_only_what_was_shown(tmp_path: Path) -> None:
    for number in range(30):
        write(tmp_path / f"{number:02}.txt", str(number))
    recorder = Recorder()
    folder = _settled(tmp_path, recorder)
    folder.scan_now(allow_deletions=True)  # nothing is held: allows nothing
    for number in range(16):
        (tmp_path / f"{number:02}.txt").unlink()
    assert folder.scan_once()["deleted"] == []
    folder.scan_now()  # a plain scan isn't a yes
    assert folder.scan_once()["deleted"] == []

    folder.scan_now(allow_deletions=True)
    failing = recorder.delete

    def qdrant_down(name: str) -> None:
        raise ConnectionError("Qdrant is unavailable")

    folder._delete = qdrant_down  # noqa: SLF001
    assert folder.scan_once()["deleted"] == []
    folder._delete = failing  # noqa: SLF001
    assert folder.scan_once()["deleted"] == []  # that yes is used up
    assert len(folder.status().held_deletions) == 16


def test_a_yes_for_some_names_deletes_only_those(tmp_path: Path) -> None:
    """One held since the names were shown was deleted with them, unseen."""

    for number in range(30):
        write(tmp_path / f"{number:02}.txt", str(number))
    folder = _settled(tmp_path, Recorder())
    for number in range(16):
        (tmp_path / f"{number:02}.txt").unlink()
    folder.scan_once()
    assert len(folder.status().held_deletions) == 16
    folder.scan_now(allow_deletions=True, names=["00.txt", "01.txt", "29.txt", "nope.txt"])
    assert folder.scan_once()["deleted"] == ["00.txt", "01.txt"]
    assert len(folder.status().held_deletions) == 14
    folder.scan_now(allow_deletions=True, names=[])
    assert folder.scan_once()["deleted"] == []


def test_an_emptied_folder_is_deleted_once_allowed(tmp_path: Path) -> None:
    write(tmp_path / "a.txt", "A")
    recorder = Recorder()
    folder = _settled(tmp_path, recorder)
    (tmp_path / "a.txt").unlink()
    folder.scan_once()
    assert folder.status().held_deletions == ["a.txt"]
    folder.scan_now(allow_deletions=True)
    assert folder.scan_once()["deleted"] == ["a.txt"]


def test_rotating_exports_and_small_folders_are_not_held(
    tmp_path: Path, notices: list[tuple[str, str]]
) -> None:
    recorder = Recorder()
    folder = _watch(tmp_path, recorder)
    for day in range(6):  # each night's twelve files replace the last night's
        for old in tmp_path.glob("*.txt"):
            old.unlink()
        for number in range(12):
            write(tmp_path / f"day{day}-{number}.txt", "x")
        folder.scan_once()
        folder.scan_once()
    assert len(recorder.indexed) == 12 and notices == []
    for old in sorted(tmp_path.glob("*.txt"))[:9]:  # nine of twelve: under the threshold
        old.unlink()
    assert len(folder.scan_once()["deleted"]) == 9 and notices == []


def test_random_deletions_match_what_an_unguarded_watcher_would_do(tmp_path: Path) -> None:
    """Small everyday changes on one disk: never held, whatever the folders look like."""

    rng = random.Random(7)
    recorder = Recorder()
    folder = _settled(tmp_path, recorder, watch_keep_paths=True)
    write(tmp_path / "keep.txt", "k")
    for _ in range(150):
        # Sorted: a listing's order is the disk's own, and made every machine's run another.
        files = sorted(p for p in tmp_path.rglob("*.txt") if p.name != "keep.txt")
        removed = rng.sample(files, min(len(files), rng.randrange(6)))
        for path in removed:
            path.unlink()
        folders = sorted(p for p in tmp_path.rglob("*") if p.is_dir())
        if folders and rng.random() < 0.2:
            victim = rng.choice(folders)
            # Ten gone at once are held, and rightly.
            if len(removed) + sum(1 for _ in victim.rglob("*.txt")) < 10:
                shutil.rmtree(victim)
        for _ in range(rng.randrange(5)):
            where = "/".join(rng.choices("abc", k=rng.randrange(3)))
            write(tmp_path / where / f"{rng.randrange(40)}.txt", str(rng.random()))
        folder.scan_once()
        folder.scan_once()
        there = {p.relative_to(tmp_path).as_posix() for p in tmp_path.rglob("*.txt")}
        assert folder.status().held_deletions == []
        assert set(recorder.indexed) == there


def test_scan_now_tries_again_what_the_file_was_not_to_blame_for(tmp_path: Path) -> None:
    for name in ("outage.txt", "corrupt.txt", "slow.txt"):
        write(tmp_path / name, name)
    recorder, clock = JobRecorder(), Clock()
    folder = retrying_watcher(tmp_path, recorder, clock)
    failures: dict[str, dict[str, bool]] = {
        "outage.txt": {"outage": True},
        "corrupt.txt": {"permanent": True},
        "slow.txt": {},
    }
    folder.scan_once()
    for _ in range(8):
        folder.scan_once()
        for number, (name, _) in enumerate(recorder.enqueued, start=1):
            if recorder.jobs[f"job-{number}"].state == "queued":
                recorder.finish(f"job-{number}", "failed", "no", **failures[name])
        clock.now += 10_000
    folder.scan_once()
    assert folder.status().gave_up == ["corrupt.txt", "outage.txt", "slow.txt"]
    sent = len(recorder.enqueued)
    folder.scan_now()
    folder.scan_once()
    assert [name for name, _ in recorder.enqueued[sent:]] == ["outage.txt"]
    assert folder.status().gave_up == ["corrupt.txt", "slow.txt"]


class _Folder:
    def __init__(self, workspace: str, held: list[str]) -> None:
        self.workspace, self.held = workspace, held
        self.asked: list[bool] = []

    def status(self) -> WatchStatus:
        reason = "share is empty" if self.held else None
        name = f"/srv/{self.workspace or 'inbox'}"
        return WatchStatus(name, 1.0, 1, [], [], [], [], self.held, reason)

    def scan_now(self, *, allow_deletions: bool = False, names: list[str] | None = None) -> None:
        self.asked.append(allow_deletions)
        self.names = names


def test_the_route_allows_the_deletions_of_one_folder() -> None:
    with keyed_client("full-key") as client:
        inbox, legal, hr = _Folder("", ["a.txt"]), _Folder("legal", ["b.txt"]), _Folder("hr", [])
        client.app.state.watcher = inbox  # type: ignore[attr-defined]
        client.app.state.watchers = [inbox, legal, hr]  # type: ignore[attr-defined]
        body = client.get("/watch", headers=FULL).json()
        assert body["held_deletions"] == ["a.txt"] and body["held_reason"] == "share is empty"
        assert body["folders"][1]["held_deletions"] == ["b.txt"]

        def scan(**sent: Any) -> int:
            return client.post("/watch/scan", headers=FULL, **sent).status_code

        assert scan() == scan(json={}) == 202
        assert scan(json={"allow_deletions": True}) == 409  # which of the two?
        assert inbox.asked == legal.asked == [False, False]
        assert scan(json={"allow_deletions": True, "workspace": "legal"}) == 202
        assert inbox.asked == [False, False] and legal.asked == [False, False, True]
        assert legal.names is None
        named = {"allow_deletions": True, "workspace": "legal", "names": ["b.txt"]}
        assert scan(json=named) == 202 and legal.names == ["b.txt"]
        assert scan(json={"allow_deletions": True, "workspace": "nope"}) == 404
        inbox.held = []
        assert scan(json={"allow_deletions": True}) == 202
        assert legal.asked[-1] is True and inbox.asked[-1] is False
