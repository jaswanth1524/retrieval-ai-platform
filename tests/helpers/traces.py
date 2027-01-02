"""Traces and their candidates, made by hand."""

from __future__ import annotations

from typing import Any

from api.tracing import QueryTrace, TraceCandidate, TraceConfig


def trace_candidate(point_id: str, score: float, selected: bool = True) -> TraceCandidate:
    return TraceCandidate(
        point_id=point_id,
        filename="a.md",
        page=1,
        section="",
        chunk_id=point_id,
        retrieval_score=0.5,
        rerank_score=score,
        kept=True,
        drop_reason=None,
        selected_for_context=selected,
        neighbor_expanded=False,
    )


def query_trace(candidates: list[TraceCandidate], config: TraceConfig | None = None) -> QueryTrace:
    return QueryTrace(
        trace_id="t",
        created_at=0.0,
        question="q",
        mode="stream",
        status="ok",
        config=config,
        candidates=candidates,
        prompt_messages=None,
        answer="a",
        cited_source_numbers=[],
        timings=None,
        error=None,
    )


def trace_config(**fields: Any) -> TraceConfig:
    values: dict[str, Any] = {
        "llm_provider": "ollama",
        "rerank_top_k": 5,
        "max_context_chunks": 5,
        "llm_temperature": 0.1,
        "rerank_min_score": 0.15,
        "fused_top_n": 20,
        "filenames": None,
    }
    values.update(fields)
    return TraceConfig(**values)


def cut_off_trace(key_name: str) -> Any:
    from api.tracing import QueryTrace

    return QueryTrace(
        trace_id="t1",
        created_at=0.0,
        question="q",
        mode="stream",
        status="ok",
        config=None,
        candidates=[],
        prompt_messages=[{"role": "user", "content": "q"}],
        answer="cut",
        cited_source_numbers=[],
        timings=None,
        error=None,
        truncated=True,
        key_name=key_name,
    )
