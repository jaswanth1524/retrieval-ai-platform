"""What the eval gates may not let through."""

from __future__ import annotations

from dataclasses import replace

import pytest

from eval.answer_eval import AnswerRow, answer_metrics, states_fact
from eval.harness import RetrievalExample
from eval.metrics import baseline_shape_problems
from eval.replay import answer_regressions


@pytest.mark.parametrize(
    ("answer", "fact", "states"),
    [
        ("It costs 160 euros [1].", "60 euros", False),
        ("It costs 1,160 euros [1].", "160 euros", False),
        ("You get 25 days [1].", "5 days", False),
        ("You get 2.5 days [1].", "5 days", False),
        ("There are 120 seats [1].", "12", False),
        ("It weighs 12.5 kg [1].", "12", False),
        ("There are 12 seats [1].", "12", True),
        ("There are 12, all told [1].", "12", True),
        ("The total is 12.", "12", True),
        ("It costs €60 [1].", "60", True),
        ("The 28-day limit applies [1].", "28", True),
        ("It weighs 12kg [1].", "12", True),
        ("The limit is one hundred eighty euros [1].", "eighty euros", True),
    ],
)
def test_a_fact_with_a_figure_is_matched_whole(answer: str, fact: str, states: bool) -> None:
    assert states_fact(answer, [fact]) is states


def _run(**aggregate: dict[str, float]) -> dict[str, object]:
    return {"k_values": [1], "question_count": 5, "fingerprint": {}, "aggregate": aggregate}


def test_a_level_or_metric_gone_since_the_baseline_fails() -> None:
    """Without its passage labels a set kept passing on the file scores alone."""

    baseline = _run(filename={"hit@1": 0.9, "mrr": 0.9}, chunk={"hit@1": 0.8})
    assert baseline_shape_problems(baseline, baseline) == []
    gone = baseline_shape_problems(_run(filename={"hit@1": 0.9, "mrr": 0.9}), baseline)
    assert any("chunk" in problem for problem in gone)
    less = baseline_shape_problems(_run(filename={"hit@1": 0.9}, chunk={"hit@1": 0.8}), baseline)
    assert any("mrr" in problem for problem in less)


def test_fewer_labelled_questions_than_the_baseline_fail() -> None:
    """Dropping the labels of the questions that miss made hit@1 perfect."""

    baseline = _run(chunk={"hit@1": 0.8}) | {"labelled": {"chunk": 5}}
    fewer = _run(chunk={"hit@1": 1.0}) | {"labelled": {"chunk": 4}}
    assert any("chunk" in problem for problem in baseline_shape_problems(fewer, baseline))
    assert baseline_shape_problems(fewer, _run(chunk={"hit@1": 0.8})) == []


def _row(contexts: list[str], answer: str = "It costs sixty euros [1].") -> AnswerRow:
    return AnswerRow(
        question="q",
        answer=answer,
        contexts=contexts,
        reference="",
        answer_status="answered",
        fact_hit=True,
    )


def test_a_replayed_answer_says_whether_its_passages_hold_the_fact() -> None:
    """A recorded reply states the fact whatever was retrieved."""

    example = RetrievalExample(
        question="q",
        reference="",
        relevant_filenames=frozenset(),
        relevant_chunk_ids=frozenset(),
        answer_contains=("60 euros", "sixty euros"),
    )
    summary = replace(example, task="summarize", filenames=frozenset({"a.md"}))
    held = answer_metrics([example], [_row(["Meals: sixty euros a day."])])
    lost = answer_metrics([example], [_row(["Hotels: 160 euros a night."])])
    assert (held["fact_in_context_rate"], lost["fact_in_context_rate"]) == (1.0, 0.0)
    assert lost["fact_hit_rate"] == 1.0
    # A summary's row holds no passages to look in.
    assert "fact_in_context_rate" not in answer_metrics([summary], [_row([""])])
    assert answer_regressions(lost, held, 0.06)
