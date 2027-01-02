"""What a trace records of the settings that moved its retrieval and its answer."""

from __future__ import annotations

import dataclasses

from api.answer_traces import TraceRecording
from api.relevance import trace_diff
from api.schemas import TraceConfigResponse
from api.tracing import TraceConfig
from tests.factories import make_test_settings
from tests.helpers.traces import query_trace, trace_candidate

CHANGED = {
    "multi_hop_retrieval": "entities",
    "query_decomposition_enabled": True,
    "query_decomposition_max_parts": 4,
    "insufficient_context_second_hop": True,
    "spreadsheet_calculations": True,
    "rerank_max_passage_chars": 1200,
    "rerank_passage_window": "best",
}
PLAIN = {
    "multi_hop_retrieval": "off",
    "query_decomposition_enabled": False,
    "query_decomposition_max_parts": 3,
    "insufficient_context_second_hop": False,
    "spreadsheet_calculations": False,
    "rerank_max_passage_chars": 800,
    "rerank_passage_window": "head",
}


def _recorded(values: dict[str, object]) -> TraceConfig:
    return TraceRecording()._trace_config(make_test_settings(**values), None)


def test_the_steps_that_change_what_is_found_are_recorded_and_compared() -> None:
    before, after = _recorded(PLAIN), _recorded(CHANGED)
    assert {name: getattr(after, name) for name in CHANGED} == CHANGED
    shown = TraceConfigResponse.model_validate(dataclasses.asdict(after)).model_dump()
    assert {name: shown[name] for name in CHANGED} == CHANGED
    candidates = [trace_candidate("p1", 0.9)]
    diff = trace_diff(query_trace(candidates, before), query_trace(candidates, after))
    assert {change.name for change in diff.settings} == set(CHANGED)


def test_a_trace_from_before_they_were_recorded_still_loads_and_compares() -> None:
    stored = {
        name: value
        for name, value in dataclasses.asdict(_recorded(PLAIN)).items()
        if name not in CHANGED
    }
    old = TraceConfig(**stored)
    assert old.multi_hop_retrieval is None
    assert TraceConfigResponse.model_validate(dataclasses.asdict(old)).rerank_passage_window is None
    candidates = [trace_candidate("p1", 0.9)]
    assert (
        trace_diff(
            query_trace(candidates, old), query_trace(candidates, _recorded(CHANGED))
        ).settings
        == []
    )
