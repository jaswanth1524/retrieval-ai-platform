"""Pass 24: the self-check's second look by meaning (SELF_CHECK_MEANING_BAR)."""

from __future__ import annotations


def test_the_untuned_floor_warning_names_a_measured_bar(caplog) -> None:  # type: ignore[no-untyped-def]
    import logging

    from api.settings import AppSettings

    with caplog.at_level(logging.WARNING, logger="api.settings"):
        AppSettings(_env_file=None, reranker_model="Xenova/ms-marco-MiniLM-L-6-v2")  # type: ignore[call-arg]
        AppSettings(_env_file=None, reranker_model="BAAI/bge-reranker-base")  # type: ignore[call-arg]
    messages = [record.getMessage() for record in caplog.records]
    assert any("best bar was 0.004" in message for message in messages)
    assert any("calibrate" in message and "bge-reranker-base" in message for message in messages)
