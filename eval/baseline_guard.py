"""A change that lowers an eval baseline has to say so (``python -m eval.baseline_guard``).

The CI gates compare a run with the baseline files in the same checkout, and ``make
eval-record`` rewrites those files: a change that made answers worse could re-record its
own bar and pass. This compares each baseline under ``eval/baselines/`` with the base
branch's. A metric that moved the wrong way, a metric removed or a baseline deleted
fails, unless ``--accept`` (in CI: the pull request's ``accept-eval-drop`` label).
"""

from __future__ import annotations

import argparse
import json
import subprocess
import sys
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

from eval.metrics import compare_to_baseline
from eval.replay import answer_regressions

BASELINES = "eval/baselines"


def dropped(before: Mapping[str, Any], after: Mapping[str, Any]) -> list[str]:
    """What ``after``, a rewritten baseline, expects less of than ``before`` did."""

    if "metrics" in before:
        return answer_regressions(dict(after.get("metrics") or {}), before["metrics"], 0.0)
    problems: list[str] = []
    for level, metrics in (before.get("aggregate") or {}).items():
        if not isinstance(metrics, Mapping):
            continue
        now = (after.get("aggregate") or {}).get(level) or {}
        problems += [f"{level}: {name} removed" for name in metrics if name not in now]
        problems += [f"{level}: {text}" for text in compare_to_baseline(now, metrics, 1e-9)]
    return problems


def _git(*args: str) -> str:
    return subprocess.run(  # noqa: S603 - git with fixed subcommands and our own refs
        ["git", *args],  # noqa: S607
        check=True,
        capture_output=True,
        text=True,
    ).stdout


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--base-ref", required=True, help="The branch to compare with.")
    parser.add_argument(
        "--accept", action="store_true", help="Report lowered baselines without failing."
    )
    args = parser.parse_args(argv)
    try:
        listed = _git("ls-tree", "--name-only", args.base_ref, f"{BASELINES}/").split()
        before = {
            name: json.loads(_git("show", f"{args.base_ref}:{name}"))
            for name in listed
            if name.endswith(".json")
        }
    except (subprocess.CalledProcessError, OSError, json.JSONDecodeError) as exc:
        print(f"error: could not read {args.base_ref}'s baselines: {exc}", file=sys.stderr)
        return 2
    problems: list[str] = []
    for name, old in sorted(before.items()):
        try:
            new = json.loads(Path(name).read_text(encoding="utf-8"))
        except FileNotFoundError:
            problems.append(f"{name}: deleted")
            continue
        except (OSError, json.JSONDecodeError) as exc:
            problems.append(f"{name}: can't be read ({exc})")
            continue
        problems += [f"{name}: {text}" for text in dropped(old, new)]
    if not problems:
        print(f"no baseline expects less than {args.base_ref}'s")
        return 0
    print(f"baselines lowered since {args.base_ref}:", file=sys.stderr)
    for problem in problems:
        print(f"  {problem}", file=sys.stderr)
    if args.accept:
        print("accepted (--accept)", file=sys.stderr)
        return 0
    print("if intended, label the pull request accept-eval-drop", file=sys.stderr)
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
