"""Pass 32: branches no test reached — the email and mailbox parsers, model-file
colocation fallbacks, and a migration bundle's workspace that can't be unpacked here."""

from __future__ import annotations

from pathlib import Path

import pytest

# --- api/model_files.py: the fallbacks when a hard link can't be made -------------------


# --- api/routes/migrate.py: a bundle's workspace that can't be unpacked here ------------


# --- eval/harness.py: the retrieval baseline gate --------------------------------------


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


# --- ANSWER_PARAPHRASES ------------------------------------------------------------------
