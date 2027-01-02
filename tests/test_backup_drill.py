"""The backup drill: a backup's originals parsed without indexing anything."""

from __future__ import annotations

import io
from pathlib import Path
from typing import Any

from fastapi.testclient import TestClient

from api.restore import DrillDocument, drill_backup
from api.scheduled_backup import ScheduledBackup
from tests.helpers.backup_admin import (
    Clock,
    admin,  # noqa: F401 - the fixture
)
from tests.helpers.files import backup_of
from tests.routes_http.support import upload_and_wait

Admin = tuple[TestClient, ScheduledBackup, Clock, Path]


def test_a_drill_parses_the_backups_originals_and_indexes_nothing(admin: Admin) -> None:  # noqa: F811
    client, backup, _, _ = admin
    for name in ("a.txt", "b.txt", "c.txt"):
        assert upload_and_wait(client, name, f"Intro\n{name} body".encode())["state"] == "done"
    (written,) = backup.run_once()
    before = client.get("/documents").json()["filenames"]

    drill = client.post(f"/backups/{written.name}/drill", params={"sample": 0}).json()
    assert drill["ok"] is True and drill["listed"] == 3 and drill["checked"] == 3
    assert all(d["chunks"] >= 1 and d["chunks_then"] == d["chunks"] for d in drill["documents"])
    sampled = client.post(f"/backups/{written.name}/drill", params={"sample": 2}).json()
    assert sampled["checked"] == 2 and sampled["listed"] == 3
    assert client.get("/documents").json()["filenames"] == before
    assert client.post("/backups/nope.zip/drill").status_code == 404


def test_a_drill_stops_at_its_time_budget() -> None:
    import io
    import itertools
    import json
    import zipfile

    from api.restore import drill_backup

    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        names = [f"d{i}.txt" for i in range(5)]
        archive.writestr(
            "manifest.json",
            json.dumps({"manifest_version": 1, "documents": [{"filename": n} for n in names]}),
        )
        for name in names:
            archive.writestr(f"originals/{name}", "Intro\nalpha")
    ticks = itertools.count()
    report = drill_backup(
        io.BytesIO(buffer.getvalue()),
        lambda name, content: 1,
        sample=None,
        max_original_bytes=1 << 20,
        stored=False,
        budget_seconds=2.5,
        clock=lambda: float(next(ticks)),
    )
    assert report.listed == 5 and len(report.documents) == 2
    assert report.problems and "Stopped after" in report.problems[0]


def test_a_scheduled_backup_whose_drill_fails_is_reported(admin: Any) -> None:  # noqa: F811
    from api.restore import DrillDocument, DrillReport
    from tests.routes_http.support import upload_and_wait

    client, backup, _, _ = admin
    assert upload_and_wait(client, "a.txt", b"Intro\nalpha")["state"] == "done"
    drilled: list[str] = []

    def drill(path: Path, settings: Any) -> DrillReport:
        drilled.append(path.name)
        return DrillReport(
            documents=[DrillDocument("a.txt", False, error="it makes no passages")], listed=1
        )

    backup._drill = drill
    (written,) = backup.run_once()
    assert drilled == [written.name]
    status = backup.by_workspace["default"]
    assert not status.ok and "restore drill: 1 of 1" in (status.error or "")
    assert "a.txt: it makes no passages" in (status.error or "")


def test_a_drill_of_every_original_that_parses_keeps_the_backup_ok(admin: Any) -> None:  # noqa: F811
    from api.chunking import HeuristicTokenCounter
    from api.routes.backup import drill_file
    from tests.routes_http.support import upload_and_wait

    client, backup, _, _ = admin
    assert upload_and_wait(client, "a.txt", b"Intro\nalpha")["state"] == "done"
    counter = HeuristicTokenCounter()
    backup._drill = lambda path, settings: drill_file(path, settings, counter, 3)
    backup.run_once()
    assert backup.by_workspace["default"].ok


def test_the_scheduled_drill_leaves_out_documents_the_backup_has_no_original_of() -> None:
    import io
    import json
    import zipfile

    from api.restore import drill_backup

    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        documents = [
            {"filename": "kept.txt", "original": "originals/kept.txt"},
            {"filename": "old.txt", "original": None},
        ]
        archive.writestr(
            "manifest.json", json.dumps({"manifest_version": 1, "documents": documents})
        )
        archive.writestr("originals/kept.txt", "Intro\nalpha")
    data = buffer.getvalue()
    every = drill_backup(io.BytesIO(data), lambda n, c: 1, sample=None, max_original_bytes=1 << 20)
    assert [d.ok for d in every.documents] == [True, False]  # the route still says so
    scheduled = drill_backup(
        io.BytesIO(data),
        lambda n, c: 1,
        sample=None,
        max_original_bytes=1 << 20,
        originals_only=True,
    )
    assert [(d.filename, d.ok) for d in scheduled.documents] == [("kept.txt", True)]
    assert scheduled.listed == 2


def _kept(tmp_path: Path, name: str, drill_ok: bool | None) -> Path:
    from api.restore import BackupCheck
    from api.scheduled_backup import save_check

    backup = tmp_path / name
    backup.write_bytes(b"zip")
    save_check(backup, BackupCheck(documents=1, originals=1, drill_ok=drill_ok))
    return backup


def test_pruning_keeps_the_last_backup_that_passed_its_drill(tmp_path: Path) -> None:
    from api.scheduled_backup import ScheduledBackup, load_check

    good = _kept(tmp_path, "docrag-20260101-000000.zip", True)
    failed = [_kept(tmp_path, f"docrag-2026010{n}-000000.zip", False) for n in (2, 3, 4)]
    loop = ScheduledBackup.__new__(ScheduledBackup)
    loop._keep, loop.checks = 2, {}
    loop._prune(tmp_path)
    assert good.exists() and not failed[0].exists() and failed[-1].exists()
    check = load_check(good)
    assert check is not None and check.restorable


def test_a_check_kept_before_drills_were_still_counts_as_good(tmp_path: Path) -> None:
    import json

    from api.scheduled_backup import ScheduledBackup, check_path

    old = _kept(tmp_path, "docrag-20260101-000000.zip", None)
    record = json.loads(check_path(old).read_text())
    del record["check"]["drill_ok"]
    check_path(old).write_text(json.dumps(record))
    newer = [_kept(tmp_path, f"docrag-2026010{n}-000000.zip", False) for n in (2, 3)]
    loop = ScheduledBackup.__new__(ScheduledBackup)
    loop._keep, loop.checks = 1, {}
    loop._prune(tmp_path)
    assert old.exists() and newer[-1].exists() and not newer[0].exists()


def test_a_drill_reports_a_damaged_original_and_goes_on() -> None:
    content = backup_of({"a.txt": b"Intro\nalpha", "b.txt": b"Intro\nbravo"})
    damaged = content.replace(b"Intro\nalpha", b"Intro\nalphX")

    report = drill_backup(
        io.BytesIO(damaged),
        lambda name, data: 1,
        sample=None,
        max_original_bytes=1 << 20,
        stored=False,
    )

    assert report.documents == [
        DrillDocument("a.txt", False, error="its original is damaged or too large"),
        DrillDocument("b.txt", True, chunks=1),
    ]
