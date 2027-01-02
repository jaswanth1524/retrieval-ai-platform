"""The Makefile's eval targets: one failing set neither hides the others nor passes."""

from __future__ import annotations

import os
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
PROD_SETS = ["handbook", "makerspace", "hard", "multihop", "multilingual"]
ANSWER_SETS = ["handbook", "followup", "compare", "unanswerable", "chain", "summary"]


def _make(tmp_path: Path, target: str, jobs: int, fails: str) -> tuple[int, str, list[str]]:
    """Run ``target`` with a ``uv`` that writes its call down and fails for ``fails``."""

    stub = tmp_path / "uv"
    stub.write_text(
        # One write per call: others append at the same moment.
        "#!/bin/bash\ncall=$*; printf '%s\\n' \"${call//$'\\n'/ }\" >> \"$CALLS\"\n"
        'case "$*" in *ingest*) ;; *"$FAILS"*) echo "hit@1: 0.1 < baseline"; exit 1 ;; esac\n'
    )
    stub.chmod(0o755)
    calls = tmp_path / "calls"
    env = {name: value for name, value in os.environ.items() if not name.startswith("MAKE")}
    done = subprocess.run(
        ["make", target, f"EVAL_JOBS={jobs}", f"EVAL_RESULTS={tmp_path / 'results'}"],
        cwd=ROOT,
        env={**env, "PATH": f"{tmp_path}:{env['PATH']}", "CALLS": str(calls), "FAILS": fails},
        capture_output=True,
        text=True,
        timeout=60,
    )
    return done.returncode, done.stdout, calls.read_text().splitlines()


@pytest.mark.parametrize("jobs", [1, 3])
def test_every_production_set_runs_after_one_fails(tmp_path: Path, jobs: int) -> None:
    code, said, calls = _make(tmp_path, "eval-retrieval-prod", jobs, "makerspace_eval.jsonl")

    assert code != 0
    for name in PROD_SETS:
        assert any("harness retrieval" in call and f"/{name}_eval.jsonl" in call for call in calls)
    assert "FAILED  eval-prod-makerspace\nhit@1: 0.1 < baseline" in said
    assert said.count("FAILED") == 1 and "ok      eval-prod-hard" in said
    # One index per collection, however many sets read it.
    assert sum("harness ingest" in call for call in calls) == 3


def test_every_replayed_set_runs_with_its_own_allowance(tmp_path: Path) -> None:
    code, said, calls = _make(tmp_path, "eval-replay", 1, "compare_eval.jsonl")

    assert code != 0 and "FAILED  eval-replay-compare" in said
    allowed = {
        name: call.split("--max-regression ")[1].split()[0]
        for name in ANSWER_SETS
        for call in calls
        if f"/{name}_eval.jsonl" in call
    }
    assert allowed == dict.fromkeys(ANSWER_SETS, "0.1") | {
        "handbook": "0.06",
        "unanswerable": "0.06",
        "chain": "0.12",
    }


def test_the_gates_pass_when_every_set_does(tmp_path: Path) -> None:
    code, said, _ = _make(tmp_path, "eval-gates", 3, "nothing fails")

    assert code == 0, said
    assert said.count("ok      eval-") == 13 and "FAILED" not in said


def test_every_push_to_main_gets_a_run_of_its_own() -> None:
    """Four merges within 40 seconds: the runs of all but the last were cancelled."""

    workflow = (ROOT / ".github/workflows/ci.yml").read_text(encoding="utf-8")
    group = next(line for line in workflow.splitlines() if line.strip().startswith("group:"))
    assert "github.event.pull_request.number || github.run_id" in group
