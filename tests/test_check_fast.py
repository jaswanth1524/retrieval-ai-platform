"""``make check-fast`` (scripts/check_fast.sh), with stand-ins for ``make`` and ``npm``."""

from __future__ import annotations

import os
import shutil
import signal
import socket
import subprocess
import time
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "check_fast.sh"
CHECKS = 10


@pytest.fixture
def checkout(tmp_path: Path) -> Path:
    """A folder with the script, and ``make`` and ``npm`` that only write down their call.

    ``STUB_<word>`` in the environment is run for the call that names the word.
    """

    (tmp_path / "scripts").mkdir()
    (tmp_path / "frontend").mkdir()
    shutil.copy(SCRIPT, tmp_path / "scripts")
    (tmp_path / "bin").mkdir()
    for name in ("make", "npm"):
        stub = tmp_path / "bin" / name
        stub.write_text(
            f'#!/bin/bash\necho "{name} $*" >> "$CALLS"\n'
            'for word in "$@"; do word=${word//[^a-z0-9]/_}; '
            'run="STUB_$word"; [ -n "${!run-}" ] && eval "${!run}"; done; exit 0\n'
        )
        stub.chmod(0o755)
    return tmp_path


def _free_port() -> int:
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        return int(probe.getsockname()[1])


def _environment(checkout: Path, port: int, **stubs: str) -> dict[str, str]:
    return {
        "PATH": f"{checkout / 'bin'}:{os.environ['PATH']}",
        "CALLS": str(checkout / "calls"),
        "CHECK_LOGS": str(checkout / "logs"),
        "CHECK_E2E_PORT": str(port),
        **{f"STUB_{word}": script for word, script in stubs.items()},
    }


def _run(checkout: Path, **stubs: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [str(checkout / "scripts" / "check_fast.sh")],
        env=_environment(checkout, _free_port(), **stubs),
        capture_output=True,
        text=True,
        timeout=60,
    )


def test_every_check_of_make_check_runs_and_passes(checkout: Path) -> None:
    done = _run(checkout)

    assert done.returncode == 0, done.stdout + done.stderr
    assert f"All {CHECKS} checks passed" in done.stdout
    calls = (checkout / "calls").read_text()
    makefile = (SCRIPT.parents[1] / "Makefile").read_text()
    gates = next(line for line in makefile.splitlines() if line.startswith("backend:"))
    for gate in gates.removeprefix("backend:").split():
        assert f"make {gate}\n" in calls
    assert "make e2e\n" in calls
    recipe = makefile[makefile.index("\nfrontend:") :].split("\n\n")[0]
    for line in recipe.splitlines():
        command = line.partition("&& ")[2]
        # The build is the browser tests' first step (frontend/playwright.config.ts).
        if command and command != "npm run build":
            assert f"{command}\n" in calls


def test_a_failure_is_named_and_the_other_checks_still_run(checkout: Path) -> None:
    done = _run(
        checkout,
        test='echo "FAILED tests/test_x.py::test_y - assert 1 == 2"; exit 1',
        typecheck_tests="echo 'no known pattern here'; exit 3",
    )

    assert done.returncode == 1
    assert "FAILED  backend-tests" in done.stdout
    assert "tests/test_x.py::test_y" in done.stdout
    assert "no known pattern here" in done.stdout  # the log's end, when nothing is named
    assert f"2 of {CHECKS} failed" in done.stdout
    assert "ok      build-and-e2e" in done.stdout


def test_a_taken_port_stops_it_before_anything_runs(checkout: Path) -> None:
    with socket.socket() as taken:
        taken.bind(("127.0.0.1", 0))
        taken.listen()
        done = subprocess.run(
            [str(checkout / "scripts" / "check_fast.sh")],
            env=_environment(checkout, taken.getsockname()[1]),
            capture_output=True,
            text=True,
            timeout=60,
        )

    assert done.returncode == 2 and "is taken" in done.stderr
    assert not (checkout / "calls").exists()


def test_stopping_it_stops_what_it_started(checkout: Path) -> None:
    pid_file = checkout / "pid"
    running = subprocess.Popen(
        [str(checkout / "scripts" / "check_fast.sh")],
        env=_environment(checkout, _free_port(), lint=f"sleep 60 & echo $! > {pid_file}; wait"),
        stdout=subprocess.DEVNULL,
    )
    try:
        deadline = time.monotonic() + 20
        while not (pid_file.exists() and pid_file.read_text().strip()):
            assert time.monotonic() < deadline
            time.sleep(0.05)
        running.send_signal(signal.SIGTERM)
        assert running.wait(timeout=20) == 130
        child = int(pid_file.read_text())
        while time.monotonic() < deadline:
            try:
                os.kill(child, 0)
            except ProcessLookupError:
                return
            time.sleep(0.05)
        raise AssertionError("a check outlived the script")
    finally:
        running.kill()
