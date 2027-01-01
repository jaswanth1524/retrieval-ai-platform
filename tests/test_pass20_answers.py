"""Pass 20: answer-path fixes."""

from __future__ import annotations

from typing import Any


def test_ragas_contexts_are_the_prompts_passages_with_their_neighbour_text() -> None:
    from eval.answer_eval import _contexts_from_prompt

    content = (
        "Question:\nHow long?\n\nContext:\n"
        "[1] filename=a.md; page=1; section=Leave\nBefore. Leave is 28 days. After.\n\n"
        "[2] filename=b.md; page=2; section=Pay\nPaid monthly.\n\n"
        "Instructions:\n- Use only the context above."
    )
    messages = [{"role": "system", "content": "s"}, {"role": "user", "content": content}]
    assert _contexts_from_prompt(messages) == [
        "Before. Leave is 28 days. After.",
        "Paid monthly.",
    ]
    assert _contexts_from_prompt([{"role": "user", "content": "no context here"}]) == []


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


def test_from_queries_sends_follow_ups_and_scoped_questions_to_review() -> None:
    from eval.generate import rows_from_queries

    common = {"status": "ok", "filenames": ["a.md"], "filenames_cited": True, "kind": "question"}
    rows, review = rows_from_queries(
        [
            {**common, "question": "How long is leave?", "created_at": 1},
            {
                **common,
                "question": "And for contractors?",
                "retrieval_query": "Contractor leave?",
                "created_at": 2,
            },
            {
                **common,
                "question": "What is it?",
                "scope": {"filenames": ["a.md"]},
                "created_at": 3,
            },
        ]
    )
    assert [r["question"] for r in rows] == ["How long is leave?"]
    assert {r["question"] for r in review} == {"And for contractors?", "What is it?"}
    assert next(r for r in review if "searched_as" in r)["searched_as"] == "Contractor leave?"
