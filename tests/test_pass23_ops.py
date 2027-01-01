"""Pass 23: migration, backup and restore fixes."""

from __future__ import annotations

from typing import Any


def test_eval_noise_and_categories_measure_what_the_gate_does() -> None:
    from eval.stats import answer_noise

    def row(status: str, labelled: bool) -> dict[str, Any]:
        return {"question": "and then?", "answer_status": status, "labelled": labelled}

    baseline = [row("answered", True), row("insufficient_context", True), row("answered", False)]
    current = [row("answered", True), row("insufficient_context", True), row("answered", False)]
    assert answer_noise(current, baseline)["answered_rate"] == (0.0, 0.0, 0.0)


def test_the_decomposed_arms_baseline_records_the_model() -> None:
    from eval.harness import settings_fingerprint
    from tests.factories import make_test_settings

    settings = make_test_settings()
    assert "llm_model" in settings_fingerprint(settings, "decomposed")
    assert "llm_model" not in settings_fingerprint(settings, "reranked")
