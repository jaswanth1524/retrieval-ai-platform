"""Pass 26: a change can't quietly lower the eval baselines it is judged against."""

from __future__ import annotations

import json
import shutil
import subprocess
from pathlib import Path

import pytest

from eval.baseline_guard import dropped, main

ANSWERS = {"fingerprint": {}, "metrics": {"fact_hit_rate": 0.9, "uncited_rate": 0.1}}
RETRIEVAL = {"fingerprint": {}, "aggregate": {"chunk": {"hit@1": 0.9, "mrr": 0.95}}}


def _with(value: dict[str, object], key: str, **change: float) -> dict[str, object]:
    copy = json.loads(json.dumps(value))
    target = copy[key] if key == "metrics" else copy[key]["chunk"]
    target.update({name.replace("_at_", "@"): number for name, number in change.items()})
    return copy


def test_a_metric_moving_the_wrong_way_is_named() -> None:
    assert dropped(ANSWERS, ANSWERS) == []
    assert dropped(ANSWERS, _with(ANSWERS, "metrics", fact_hit_rate=0.95)) == []
    assert "fact_hit_rate" in dropped(ANSWERS, _with(ANSWERS, "metrics", fact_hit_rate=0.8))[0]
    # Lower is better for this one, so a rise is the drop.
    assert "uncited_rate" in dropped(ANSWERS, _with(ANSWERS, "metrics", uncited_rate=0.2))[0]
    assert "hit@1" in dropped(RETRIEVAL, _with(RETRIEVAL, "aggregate", hit_at_1=0.8))[0]
    # A metric taken out of the file is a way to lower the bar too.
    assert dropped(RETRIEVAL, {"aggregate": {"chunk": {"mrr": 0.95}}}) != []
    assert dropped(ANSWERS, {"metrics": {"fact_hit_rate": 0.9}}) != []


@pytest.mark.skipif(shutil.which("git") is None, reason="needs git")
def test_changed_baselines_are_compared_with_the_base_branch(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    def git(*args: str) -> None:
        subprocess.run(  # noqa: S603 - git on this test's own repository
            ["git", "-c", "user.name=t", "-c", "user.email=t@example.invalid", *args],  # noqa: S607
            cwd=tmp_path,
            check=True,
            capture_output=True,
        )

    baselines = tmp_path / "eval" / "baselines"
    baselines.mkdir(parents=True)
    (baselines / "answers_a.json").write_text(json.dumps(ANSWERS))
    (baselines / "b_reranked.json").write_text(json.dumps(RETRIEVAL))
    git("init", "-q", "-b", "main")
    git("add", ".")
    git("commit", "-q", "-m", "base")
    monkeypatch.chdir(tmp_path)
    assert main(["--base-ref", "main"]) == 0
    # A new baseline has nothing to be lower than.
    (baselines / "answers_new.json").write_text(json.dumps(ANSWERS))
    assert main(["--base-ref", "main"]) == 0
    lower = _with(ANSWERS, "metrics", fact_hit_rate=0.5)
    (baselines / "answers_a.json").write_text(json.dumps(lower))
    assert main(["--base-ref", "main"]) == 1
    assert "answers_a.json" in capsys.readouterr().err
    assert main(["--base-ref", "main", "--accept"]) == 0
    (baselines / "answers_a.json").write_text(json.dumps(ANSWERS))
    (baselines / "b_reranked.json").unlink()
    assert main(["--base-ref", "main"]) == 1
    assert main(["--base-ref", "no-such-branch"]) == 2
