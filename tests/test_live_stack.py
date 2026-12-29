"""``make live-stack`` (scripts/live_stack.sh), with stand-ins for Docker, uv and curl."""

from __future__ import annotations

import os
import subprocess
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "live_stack.sh"
STUBS = {
    "docker": """
echo "$*" >> "$CALLS"
case "$1" in
  run) : > "$RUNNING/$5" ;;
  port) echo 127.0.0.1:6000 ;;
  rm) rm -f "$RUNNING/$3" ;;
  container) [ -e "$RUNNING/$3" ] ;;
esac""",
    # What `uv run python -c ...` prints: the stand-in for Python below.
    "uv": 'echo "$BIN/python"',
    "python": """
[ "$1" = -c ] && { echo 7000; exit 0; }
echo "cwd $PWD" >> "$CALLS"
[ -n "${BROKEN-}" ] && { echo "chunk_size_tokens: not a number"; exit 1; }
trap 'exit 0' TERM
: > started
while :; do sleep 0.05; done""",
    # Qdrant always answers; the server from when it runs (both work in the stack's folder).
    "curl": """
case "$*" in *readyz*) exit 0 ;; esac
[ -e started ] || exit 7
echo "{\\"status\\":\\"${STATUS-ok}\\"}"
""",
}


@pytest.fixture
def env(tmp_path: Path) -> dict[str, str]:
    for folder in ("bin", "running", "tmp"):
        (tmp_path / folder).mkdir()
    for name, body in STUBS.items():
        (tmp_path / "bin" / name).write_text(f"#!/bin/bash\n{body}\n")
        (tmp_path / "bin" / name).chmod(0o755)
    return {
        "PATH": f"{tmp_path / 'bin'}:{os.environ['PATH']}",
        "HOME": str(tmp_path),
        "TMPDIR": str(tmp_path / "tmp"),
        "BIN": str(tmp_path / "bin"),
        "RUNNING": str(tmp_path / "running"),
        "CALLS": str(tmp_path / "calls"),
    }


def _run(env: dict[str, str], *args: str, **more: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [str(SCRIPT), *args], env={**env, **more}, capture_output=True, text=True, timeout=60
    )


def _left(env: dict[str, str]) -> list[str]:
    return [*os.listdir(env["TMPDIR"]), *os.listdir(env["RUNNING"])]


def test_a_stack_starts_outside_the_repo_and_is_removed(env: dict[str, str]) -> None:
    done = _run(env)
    (folder,) = Path(env["TMPDIR"]).iterdir()
    try:
        assert done.returncode == 0 and "Ready in" in done.stdout, done.stderr
        # The repo's .env is read from the working directory.
        calls = Path(env["CALLS"]).read_text()
        assert folder.name in calls.split("cwd ")[1].splitlines()[0]
        pid = int((folder / "pid").read_text())
        os.kill(pid, 0)
    finally:
        removed = _run(env, "down")
    assert removed.returncode == 0, removed.stderr
    assert _left(env) == []
    with pytest.raises(ProcessLookupError):
        os.kill(pid, 0)


def test_a_server_that_dies_shows_why_and_leaves_nothing(env: dict[str, str]) -> None:
    done = _run(env, BROKEN="1")

    assert done.returncode == 1
    assert "chunk_size_tokens: not a number" in done.stderr
    assert _left(env) == []


def test_a_missing_model_server_is_said(env: dict[str, str]) -> None:
    done = _run(env, STATUS="degraded")
    _run(env, "down")

    assert done.returncode == 0 and "something is missing" in done.stdout


def test_down_touches_only_its_own(env: dict[str, str], tmp_path: Path) -> None:
    other = tmp_path / "data"
    other.mkdir()
    (other / "container").write_text("retrieval-ai-platform-qdrant-1")
    refused = _run(env, "down", str(other))
    assert refused.returncode == 2 and other.exists()
    assert not Path(env["CALLS"]).exists()  # no docker rm

    first, second = _run(env), _run(env)
    assert first.returncode == second.returncode == 0
    folders = sorted(Path(env["TMPDIR"]).iterdir())
    try:
        assert _run(env, "down").returncode == 2  # which one?
        assert sorted(Path(env["TMPDIR"]).iterdir()) == folders
    finally:
        for folder in folders:
            _run(env, "down", str(folder))
    assert _left(env) == []
