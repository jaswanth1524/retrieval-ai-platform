"""The CI jobs (.github/workflows/ci.yml): splitting them must not drop a step."""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any

import yaml

ROOT = Path(__file__).resolve().parents[1]
JOBS: dict[str, Any] = yaml.safe_load((ROOT / ".github/workflows/ci.yml").read_text())["jobs"]


def _commands(job: str) -> str:
    return "\n".join(str(step.get("run", "")) for step in JOBS[job]["steps"])


def test_each_half_of_the_qdrant_job_has_its_steps() -> None:
    parts = JOBS["qdrant"]["strategy"]["matrix"]["part"]
    steps = dict.fromkeys(parts, "")
    indexed: set[tuple[str, str]] = set()
    for step in JOBS["qdrant"]["steps"]:
        named = re.search(r"matrix\.part == '(\w+)'", str(step.get("if", "")))
        # A misspelt part would never run, and the job would still pass.
        assert named is None or named[1] in parts, step
        runs = str(step.get("run", ""))
        for part in parts if named is None else [named[1]]:
            steps[part] += runs
            if collection := step.get("env", {}).get("QDRANT_COLLECTION"):
                if "harness ingest" in runs:
                    indexed.add((part, collection))
                # Each half has its own Qdrant: what it searches, it indexed.
                assert (part, collection) in indexed, step["name"]

    assert "test_qdrant_server.py" in steps["retrieval"]
    assert {"mixed", "makerspace", "shapes"} <= set(
        re.findall(r"datasets/(\w+)_eval", steps["retrieval"])
    )
    assert "datasets/handbook_eval" in steps["answers"]
    replayed = {path.stem for path in (ROOT / "eval/baselines/replies").glob("*.jsonl")}
    for name in replayed:
        assert re.search(rf"\b{name}\b", steps["answers"]), name


def test_every_backend_gate_runs_somewhere() -> None:
    assert "--dist loadfile" in _commands("backend")
    assert "--cov-fail-under=92" in _commands("backend")
    checks = _commands("checks")
    for gate in (
        "ruff check .",
        "ruff format --check .",
        "make lint-ci",
        "mypy api eval cli",
        "make cli-smoke",
        "make validate-evals",
        "pip-audit",
        '--base-ref "$BASE_SHA"',
        '--base-ref "$BEFORE"',
    ):
        assert gate in checks, gate
    # The guard on main reads the merged pull request's labels.
    assert JOBS["checks"]["permissions"]["pull-requests"] == "read"


def test_a_manual_start_can_run_the_weekly_evals_alone() -> None:
    for name, job in JOBS.items():
        condition = str(job.get("if", ""))
        by_hand = "github.event_name ==" not in condition or "workflow_dispatch" in condition
        if by_hand and name != "eval-prod":
            assert "!inputs.eval_prod_only" in condition, name
    assert "eval_prod_only" not in str(JOBS["eval-prod"]["if"])
