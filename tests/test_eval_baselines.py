"""Eval baselines: what they record, and which runs they may judge."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from eval.baseline_guard import dropped
from eval.harness import RetrievalExample, main, run_answer_eval
from tests.helpers.eval_runs import Collab
from tests.test_eval_harness import ScriptedGenerator


def test_an_answer_baseline_from_another_setup_is_refused(tmp_path: Any) -> None:
    import json

    from eval.harness import _check_answer_baseline

    metrics = {"fact_hit_rate": 1.0, "unsupported_numbers_mean": 0.0}
    run = tmp_path / "run.json"
    baseline = tmp_path / "baseline.json"

    def write(path: Any, fingerprint: dict[str, Any], values: dict[str, float]) -> None:
        path.write_text(json.dumps({"fingerprint": fingerprint, "metrics": values}))

    write(run, {"question_count": 5, "platform_machine": "x86_64"}, metrics)
    write(baseline, {"question_count": 19, "platform_machine": "arm64"}, metrics)
    assert _check_answer_baseline(run, baseline, 0.0) == 1  # a --limit 5 run
    write(baseline, {"question_count": 5, "platform_machine": "arm64"}, metrics)
    assert _check_answer_baseline(run, baseline, 0.0) == 0  # only the machine differs
    write(run, {"question_count": 5}, {**metrics, "unsupported_numbers_mean": 0.5})
    assert _check_answer_baseline(run, baseline, 0.1) == 1  # now gated


def test_a_baseline_with_no_fingerprint_is_warned_about(
    tmp_path: Any, capsys: pytest.CaptureFixture[str]
) -> None:
    from eval.harness import _check_answer_baseline

    run = tmp_path / "run.json"
    baseline = tmp_path / "baseline.json"
    run.write_text(json.dumps({"fingerprint": {"question_count": 5}, "metrics": {}}))
    baseline.write_text(json.dumps({"metrics": {}}))
    assert _check_answer_baseline(run, baseline, 0.0) == 0
    assert "records no fingerprint" in capsys.readouterr().err


def test_every_answer_baseline_records_the_history_and_continue_settings() -> None:
    from pathlib import Path

    for path in sorted(Path("eval/baselines").glob("answers_*.json")):
        fingerprint = json.loads(path.read_text(encoding="utf-8"))["fingerprint"]
        assert fingerprint["conversation_max_history_messages"] == 12, path
        assert fingerprint["auto_continue_max"] == 0, path


def test_the_decomposed_arms_baseline_records_the_model() -> None:
    from eval.harness import settings_fingerprint
    from tests.factories import make_test_settings

    settings = make_test_settings()
    assert "llm_model" in settings_fingerprint(settings, "decomposed")
    assert "llm_model" not in settings_fingerprint(settings, "reranked")


def test_the_retrieval_baseline_gate(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    import copy
    import json

    from eval.harness import _check_baseline

    committed = Path("eval/baselines/handbook_reranked.json")
    baseline = json.loads(committed.read_text())
    assert _check_baseline(copy.deepcopy(baseline), committed, 0.06) == 0

    worse = copy.deepcopy(baseline)
    worse["aggregate"]["chunk"]["hit@1"] -= 0.2
    # The machine only explains a drift (CI's baseline is amd64): noted, still compared.
    worse["fingerprint"]["platform_machine"] = "other"
    assert _check_baseline(worse, committed, 0.06) == 1
    out = capsys.readouterr()
    assert "platform_machine changed since the baseline" in out.out
    assert "chunk: hit@1" in out.err

    # A setting that moves the ranking measures something else: not comparable.
    changed = copy.deepcopy(baseline)
    changed["fingerprint"]["rerank_top_k"] = 99
    assert _check_baseline(changed, committed, 0.06) == 2

    other = copy.deepcopy(baseline)
    other["question_count"] = baseline["question_count"] + 1
    assert _check_baseline(other, committed, 0.06) == 2

    assert _check_baseline(baseline, tmp_path / "missing.json", 0.06) == 2
    listed = tmp_path / "list.json"
    listed.write_text("[]")
    assert _check_baseline(baseline, listed, 0.06) == 2


def _example(question: str, relevant: tuple[str, ...] = (), **fields: Any) -> RetrievalExample:
    return RetrievalExample(question, None, frozenset(relevant), frozenset(), **fields)


def _answer_run(tmp_path: Path, name: str, reply: str) -> Path:
    examples = [
        *(_example(f"q{n}?", ("a.md",), answer_contains=("c1",)) for n in range(4)),
        _example("unknown?", expect_no_context=True),
    ]
    path = tmp_path / name
    assert run_answer_eval(examples, Collab(ScriptedGenerator(reply)), path) == 0  # type: ignore[arg-type]
    return path


def test_a_baseline_made_from_a_run_says_what_is_noise(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    from eval.harness import _check_answer_baseline

    good = _answer_run(tmp_path, "good.json", "It is c1 [1].")
    worse = _answer_run(tmp_path, "worse.json", "It is something else [1].")
    baseline = tmp_path / "baseline.json"
    assert main(["baseline-from", str(good), str(baseline)]) == 0
    capsys.readouterr()
    assert _check_answer_baseline(worse, baseline, 0.06) == 1
    assert "note: fact_hit_rate -1.000" in capsys.readouterr().err
    assert _check_answer_baseline(good, baseline, 0.0) == 0

    kept = json.loads(baseline.read_text())
    whole = json.loads(good.read_text())
    # What the note reads and no more: the answers and their passages stay out of git.
    assert set(kept["examples"][0]) == {"question", "fact_hit", "answer_status", "labelled"}
    assert (kept["fingerprint"], kept["metrics"]) == (whole["fingerprint"], whole["metrics"])
    # The guard judges the metrics alone, whether or not a side has rows.
    bare = {"fingerprint": kept["fingerprint"], "metrics": kept["metrics"]}
    assert dropped(bare, kept) == [] and dropped(kept, bare) == []


def test_a_baseline_keeps_a_failed_rows_error(tmp_path: Path) -> None:
    failed = {"question": "q", "answer": "", "answer_status": "error", "error": "timeout"}
    path, baseline = tmp_path / "run.json", tmp_path / "baseline.json"
    path.write_text(json.dumps({"fingerprint": {}, "metrics": {}, "examples": [failed]}))
    assert main(["baseline-from", str(path), str(baseline)]) == 0
    (row,) = json.loads(baseline.read_text())["examples"]
    assert row == {"question": "q", "answer_status": "error", "error": "timeout"}
