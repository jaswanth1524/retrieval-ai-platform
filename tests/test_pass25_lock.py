"""Pass 25: one server process per data directory (PROCESS_LOCK_PATH)."""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

import pytest

from api.process_lock import AlreadyRunningError, acquire_process_lock
from tests.routes_http.support import keyed_client, make_settings


def test_a_second_process_is_refused_until_the_first_lets_go(tmp_path: Path) -> None:
    path = str(tmp_path / "data" / "docrag.lock")
    first = acquire_process_lock(path)
    assert first is not None
    other = (
        "import sys; from api.process_lock import acquire_process_lock\n"
        "acquire_process_lock(sys.argv[1])"
    )
    refused = subprocess.run(  # noqa: S603 - this test's own interpreter and script
        [sys.executable, "-c", other, path], capture_output=True, text=True, check=False
    )
    assert refused.returncode != 0 and "PROCESS_LOCK_PATH" in refused.stderr
    first.release()
    again = subprocess.run(  # noqa: S603
        [sys.executable, "-c", other, path], capture_output=True, text=True, check=False
    )
    assert again.returncode == 0, again.stderr


def test_the_server_holds_the_lock_while_it_runs(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = str(tmp_path / "docrag.lock")
    settings = make_settings(api_key="k", process_lock_path=path)
    monkeypatch.setattr("api.main.get_app_settings", lambda: settings)
    with keyed_client("k", process_lock_path=path):
        with pytest.raises(AlreadyRunningError):
            acquire_process_lock(path)
    lock = acquire_process_lock(path)
    assert lock is not None
    lock.release()


def test_no_path_or_an_unwritable_one_does_not_stop_the_server(tmp_path: Path) -> None:
    assert acquire_process_lock("") is None
    blocker = tmp_path / "a-file"
    blocker.write_text("")
    assert acquire_process_lock(str(blocker / "docrag.lock")) is None
