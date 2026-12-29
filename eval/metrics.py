"""Retrieval-quality metrics for DocRAG's eval harness.

Pure functions over ranked ID lists and relevant-ID sets — no models, no I/O — so
they run in CI as ordinary unit tests. The harness (``eval/harness.py``) produces
the ranked lists by driving the real pipeline; these functions score them.

A "ranked" list is the ordered identifiers a retrieval run returned (filenames or
chunk_ids, most-relevant first). "relevant" is the labeled ground-truth set for a
question. Metrics are computed independently at each requested cutoff ``k``.
"""

from __future__ import annotations

import math
from collections.abc import Mapping, Sequence
from collections.abc import Set as AbstractSet
from typing import Any


def reciprocal_rank(ranked: Sequence[str], relevant: AbstractSet[str]) -> float:
    """Reciprocal of the 1-based rank of the first relevant item, or 0.0 if none."""

    for index, item in enumerate(ranked, start=1):
        if item in relevant:
            return 1.0 / index
    return 0.0


def hit_at_k(ranked: Sequence[str], relevant: AbstractSet[str], k: int) -> float:
    """1.0 if any relevant item appears in the top-k, else 0.0."""

    return 1.0 if any(item in relevant for item in ranked[:k]) else 0.0


def recall_at_k(ranked: Sequence[str], relevant: AbstractSet[str], k: int) -> float:
    """Fraction of the relevant set found in the top-k. 0.0 when nothing is relevant."""

    if not relevant:
        return 0.0
    found = len({item for item in ranked[:k]} & set(relevant))
    return found / len(relevant)


def ndcg_at_k(ranked: Sequence[str], relevant: AbstractSet[str], k: int) -> float:
    """Binary-relevance nDCG@k: rewards relevant items ranked higher, not just present.

    hit@k and recall@k can't tell rank 1 from rank k; once both saturate, this still
    moves when a relevant item drops a place. 0.0 when nothing is relevant.
    """

    if not relevant:
        return 0.0
    seen: set[str] = set()
    dcg = 0.0
    for index, item in enumerate(ranked[:k], start=1):
        if item in relevant and item not in seen:
            seen.add(item)
            dcg += 1.0 / math.log2(index + 1)
    ideal = sum(1.0 / math.log2(index + 1) for index in range(1, min(len(relevant), k) + 1))
    return dcg / ideal


def score_ranking(
    ranked: Sequence[str], relevant: AbstractSet[str], ks: Sequence[int]
) -> dict[str, float]:
    """Score one ranked list at every cutoff in ``ks`` plus MRR (cutoff-independent)."""

    scores: dict[str, float] = {"mrr": reciprocal_rank(ranked, relevant)}
    for k in ks:
        scores[f"hit@{k}"] = hit_at_k(ranked, relevant, k)
        scores[f"recall@{k}"] = recall_at_k(ranked, relevant, k)
        scores[f"ndcg@{k}"] = ndcg_at_k(ranked, relevant, k)
    return scores


def aggregate(rows: Sequence[Mapping[str, float]]) -> dict[str, float]:
    """Mean of each metric across per-question score rows. Empty input -> empty dict.

    Assumes every row carries the same metric keys (they do — all come from
    ``score_ranking`` with the same ``ks``).
    """

    if not rows:
        return {}
    keys = list(rows[0].keys())
    count = len(rows)
    return {key: sum(row[key] for row in rows) / count for key in keys}


def compare_to_baseline(
    current: Mapping[str, float],
    baseline: Mapping[str, float],
    max_regression: float,
) -> list[str]:
    """Return human-readable regression messages for metrics that dropped too far.

    A metric regresses when ``current < baseline - max_regression``. Metrics present
    in the baseline but absent from ``current`` are skipped (``baseline_shape_problems``
    refuses such a run). Returns an empty list when nothing regressed.
    """

    regressions: list[str] = []
    for key, baseline_value in baseline.items():
        current_value = current.get(key)
        if current_value is None:
            continue
        if current_value < baseline_value - max_regression:
            regressions.append(
                f"{key}: {current_value:.4f} < baseline {baseline_value:.4f} "
                f"(allowed drop {max_regression:.4f})"
            )
    return regressions


def baseline_shape_problems(current: Mapping[str, Any], baseline: Mapping[str, Any]) -> list[str]:
    """Reasons ``baseline`` can't judge ``current`` — empty when they are comparable.

    ``compare_to_baseline`` skips metrics one side lacks, so without this a baseline
    from other cutoffs, another dataset or an unlabeled run passed every time.
    """

    problems: list[str] = []
    if list(current.get("k_values", [])) != list(baseline.get("k_values", [])):
        problems.append(
            f"k values differ: {current.get('k_values')} vs baseline {baseline.get('k_values')}"
        )
    if current.get("question_count") != baseline.get("question_count"):
        problems.append(
            f"question count differs: {current.get('question_count')} vs baseline "
            f"{baseline.get('question_count')} (a different dataset?)"
        )
    current_arm = current.get("fingerprint", {}).get("arm", "reranked")
    baseline_arm = baseline.get("fingerprint", {}).get("arm", "reranked")
    if current_arm != baseline_arm:
        problems.append(f"arm differs: {current_arm} vs baseline {baseline_arm}")
    # A setting both runs recorded and that differs measured something else: the
    # comparison only noted it, so a baseline kept passing after a change that moved the
    # ranking, and its allowed drop quietly absorbed the change. Settings only one side
    # recorded (a baseline from before the key existed) stay a note.
    current_print = current.get("fingerprint", {})
    baseline_print = baseline.get("fingerprint", {})
    # The machine is recorded to explain a drift, not to refuse a run: CI's baseline is
    # amd64, and a developer's arm64 laptop must still be able to compare against it.
    # Which server (its address, its release) a --server run measured is noted, not a
    # refusal either: the settings it reports are what decide.
    ignored = {"arm", "platform_machine", "server", "server_version"}
    for key in sorted(set(current_print) & set(baseline_print) - ignored):
        if current_print[key] != baseline_print[key]:
            problems.append(
                f"{key} differs: {current_print[key]!r} vs baseline {baseline_print[key]!r} "
                "(re-measure the baseline with --output if the change is intended)"
            )
    current_agg = current.get("aggregate", {})
    baseline_agg = baseline.get("aggregate", {})
    shared = [
        (level, key)
        for level, metrics in baseline_agg.items()
        for key in metrics
        if key in current_agg.get(level, {})
    ]
    if not shared:
        problems.append("no metric is present in both runs (unlabeled dataset?)")
        return problems
    # A level the baseline measured and this run didn't was skipped, and the gate passed
    # on what was left of it.
    problems.extend(
        f"{level} {key} is in the baseline, missing from this run (labels gone?)"
        for level, metrics in baseline_agg.items()
        for key in metrics
        if (level, key) not in shared
    )
    labelled = current.get("labelled", {})
    problems.extend(
        f"questions labelled at the {level} level differ: {labelled.get(level, 0)} vs "
        f"baseline {count}"
        for level, count in baseline.get("labelled", {}).items()
        if labelled.get(level, 0) != count
    )
    return problems
