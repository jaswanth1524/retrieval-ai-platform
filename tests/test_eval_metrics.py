from __future__ import annotations

from typing import Any

from eval.compare import Run
from eval.metrics import (
    aggregate,
    compare_to_baseline,
    hit_at_k,
    recall_at_k,
    reciprocal_rank,
    score_ranking,
)


def test_reciprocal_rank_uses_first_relevant_position() -> None:
    assert reciprocal_rank(["a", "b", "c"], {"b"}) == 0.5
    assert reciprocal_rank(["a", "b", "c"], {"a"}) == 1.0
    assert reciprocal_rank(["a", "b", "c"], {"c"}) == 1.0 / 3


def test_reciprocal_rank_zero_when_no_relevant() -> None:
    assert reciprocal_rank(["a", "b"], {"z"}) == 0.0
    assert reciprocal_rank([], {"a"}) == 0.0


def test_hit_at_k_respects_cutoff() -> None:
    assert hit_at_k(["a", "b", "c"], {"c"}, 3) == 1.0
    assert hit_at_k(["a", "b", "c"], {"c"}, 2) == 0.0


def test_recall_at_k_counts_distinct_found() -> None:
    assert recall_at_k(["a", "b", "c"], {"a", "c"}, 3) == 1.0
    assert recall_at_k(["a", "b", "c"], {"a", "z"}, 3) == 0.5
    # duplicates in the ranking never inflate recall
    assert recall_at_k(["a", "a", "a"], {"a", "b"}, 3) == 0.5


def test_recall_at_k_zero_when_relevant_empty() -> None:
    assert recall_at_k(["a", "b"], set(), 3) == 0.0


def test_score_ranking_emits_all_requested_keys() -> None:
    scores = score_ranking(["a", "b"], {"a"}, ks=(1, 2))
    assert set(scores) == {
        "mrr",
        "hit@1",
        "recall@1",
        "ndcg@1",
        "hit@2",
        "recall@2",
        "ndcg@2",
    }
    assert scores["hit@1"] == 1.0
    assert scores["mrr"] == 1.0


def test_aggregate_means_across_rows() -> None:
    rows = [{"mrr": 1.0, "hit@1": 1.0}, {"mrr": 0.0, "hit@1": 0.0}]
    assert aggregate(rows) == {"mrr": 0.5, "hit@1": 0.5}


def test_aggregate_empty_returns_empty() -> None:
    assert aggregate([]) == {}


def test_compare_to_baseline_flags_regression_beyond_tolerance() -> None:
    regressions = compare_to_baseline({"mrr": 0.80}, {"mrr": 0.90}, max_regression=0.05)
    assert len(regressions) == 1
    assert "mrr" in regressions[0]


def test_compare_to_baseline_allows_within_tolerance() -> None:
    assert compare_to_baseline({"mrr": 0.86}, {"mrr": 0.90}, max_regression=0.05) == []


def test_compare_to_baseline_skips_missing_current_keys() -> None:
    assert compare_to_baseline({}, {"mrr": 0.90}, max_regression=0.05) == []


def test_ndcg_rewards_rank_not_just_presence() -> None:
    from eval.metrics import ndcg_at_k

    assert ndcg_at_k(["a", "b"], {"a"}, 2) == 1.0
    assert 0.6 < ndcg_at_k(["b", "a"], {"a"}, 2) < 0.64  # 1/log2(3)
    assert ndcg_at_k(["b", "c"], {"a"}, 2) == 0.0
    assert ndcg_at_k(["a"], set(), 1) == 0.0
    # Two relevant, both found: perfect only in the first two places.
    assert ndcg_at_k(["a", "b", "x"], {"a", "b"}, 3) == 1.0
    assert ndcg_at_k(["x", "a", "b"], {"a", "b"}, 3) < 1.0


def test_a_metric_change_carries_a_paired_bootstrap_interval() -> None:
    from eval.compare import diff_runs, format_diff, paired_interval

    def run(hits: list[float]) -> Run:
        return Run(
            "retrieval",
            {
                "aggregate": {"filename": {"hit@1": sum(hits) / len(hits)}},
                "per_question": [
                    {"question": f"q{i}", "filename": {"hit@1": hit}} for i, hit in enumerate(hits)
                ],
            },
        )

    # One question of twenty flipped: an interval that spans 0.
    one_flip = diff_runs(run([1.0] * 10 + [0.0] * 10), run([1.0] * 11 + [0.0] * 9))
    low, high = one_flip.intervals["filename hit@1"]
    assert low <= 0 <= high
    assert "may be noise" in format_diff(one_flip)
    # Every question got better: clear of 0.
    all_up = diff_runs(run([0.0] * 20), run([1.0] * 20))
    assert all_up.intervals["filename hit@1"][0] > 0
    assert paired_interval([(0.0, 1.0)]) is None


def test_a_paired_bootstrap_tells_one_question_from_a_real_drop() -> None:
    from eval.stats import answer_noise, paired_bootstrap

    same = [1.0] * 11 + [0.0]
    one_flip = [1.0] * 10 + [0.0, 0.0]
    change, low, high = paired_bootstrap(one_flip, same)
    assert round(change, 3) == -0.083 and low <= 0 <= high
    change, low, high = paired_bootstrap([0.0] * 12, [1.0] * 12)
    assert change == -1.0 and high < 0

    rows = [{"question": f"q{i}", "answer_status": "answered", "fact_hit": True} for i in range(6)]
    worse = [dict(r) for r in rows]
    worse[0]["fact_hit"] = False
    noise = answer_noise(worse, rows)
    assert noise["fact_hit_rate"][1] <= 0 <= noise["fact_hit_rate"][2]


def test_eval_noise_and_categories_measure_what_the_gate_does() -> None:
    from eval.stats import answer_noise

    def row(status: str, labelled: bool) -> dict[str, Any]:
        return {"question": "and then?", "answer_status": status, "labelled": labelled}

    baseline = [row("answered", True), row("insufficient_context", True), row("answered", False)]
    current = [row("answered", True), row("insufficient_context", True), row("answered", False)]
    assert answer_noise(current, baseline)["answered_rate"] == (0.0, 0.0, 0.0)
