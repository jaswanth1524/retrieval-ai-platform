"""Merging several retrievals into one answer's: a compound question's parts
(``PipelineCore._retrieve_parts``) and one question asked across workspaces
(``PipelineCore._retrieve_for_answer``). Plain functions over ``RetrievalPhase``;
moved out of ``api/pipeline_core.py`` (pass 34).
"""

from __future__ import annotations

import dataclasses
from collections.abc import Callable, Sequence
from dataclasses import replace
from typing import Any

from api.answer_run import RetrievalPhase
from api.embeddings import EmbeddedText
from api.repository import LegRanks
from api.reranking import RerankedChunk


@dataclasses.dataclass(frozen=True)
class SharedSearch:
    """A query searched once for several retrievals (a compound question's parts)."""

    query: str
    embedding: EmbeddedText
    points: list[Any]
    leg_ranks: LegRanks


def merge_leg_ranks(into: LegRanks, ranks: LegRanks) -> None:
    """``ranks`` noted in ``into``, keeping each point's best rank per leg."""

    for point, (dense, sparse) in ranks.items():
        current = into.setdefault(point, [None, None])
        for index, rank in ((0, dense), (1, sparse)):
            held = current[index]
            if rank is not None and (held is None or rank < held):
                current[index] = rank


def take_in_turn(phases: Sequence[RetrievalPhase], limit: int) -> list[RerankedChunk]:
    """The parts' kept passages taken in turn — each part's best first, then each
    one's second, … — once each, cut at ``limit``: the prompt's first passages cover
    every part."""

    merged: list[RerankedChunk] = []
    seen: set[str] = set()
    for rank in range(max((len(phase.context_chunks) for phase in phases), default=0)):
        for phase in phases:
            if rank < len(phase.context_chunks):
                chunk = phase.context_chunks[rank]
                if chunk.point_id not in seen:
                    seen.add(chunk.point_id)
                    merged.append(chunk)
    return merged[:limit]


def _unique[T](items: Sequence[T], key: Callable[[T], str]) -> list[T]:
    out: list[T] = []
    keys: set[str] = set()
    for item in items:
        if key(item) not in keys:
            keys.add(key(item))
            out.append(item)
    return out


def merge_parts(
    phases: Sequence[RetrievalPhase],
    questions: Sequence[str],
    decompose_ms: float,
    expanded: list[RerankedChunk],
    context_expansion_ms: float,
) -> RetrievalPhase:
    """A compound question's retrieval from its parts' (``phases``, one per question
    in ``questions``), with ``expanded`` (``take_in_turn``'s passages, widened) as its
    context."""

    leg_ranks: dict[str, list[int | None]] = {}
    for phase in phases:
        for point, ranks in phase.leg_ranks.items():
            leg_ranks.setdefault(point, ranks)
    return RetrievalPhase(
        context_chunks=expanded,
        fused_candidates=_unique(
            [c for phase in phases for c in phase.fused_candidates], lambda c: c.point_id
        ),
        scored_chunks=sorted(
            _unique(
                sorted(
                    (c for phase in phases for c in phase.scored_chunks),
                    key=lambda c: -c.rerank_score,
                ),
                lambda c: c.point_id,
            ),
            key=lambda c: -c.rerank_score,
        ),
        embed_ms=sum(phase.embed_ms for phase in phases),
        search_ms=sum(phase.search_ms for phase in phases),
        rerank_ms=sum(phase.rerank_ms for phase in phases),
        rerank_wait_ms=sum(phase.rerank_wait_ms for phase in phases),
        # The decomposition is a query rewrite, as the expansion is.
        query_expansion_ms=decompose_ms,
        context_expansion_ms=context_expansion_ms,
        diversity_dropped_ids=frozenset().union(*(p.diversity_dropped_ids for p in phases)),
        relative_cut_ids=frozenset().union(*(p.relative_cut_ids for p in phases)),
        query_variants=list(questions),
        # Weak only when no part found a passage clearing the bar.
        below_min_score=all(phase.below_min_score for phase in phases),
        leg_ranks=leg_ranks,
    )


def in_workspace(phase: RetrievalPhase, workspace: str, *, prefixed: bool) -> RetrievalPhase:
    """``phase``'s passages tagged with ``workspace``; with ``prefixed``, their point
    ids (and the drop sets and leg ranks keyed by them) carry it too."""

    def pid(point_id: str) -> str:
        return f"{workspace}:{point_id}" if prefixed else point_id

    def tag(chunk: RerankedChunk) -> RerankedChunk:
        return replace(chunk, workspace=workspace, point_id=pid(chunk.point_id))

    return replace(
        phase,
        context_chunks=[tag(c) for c in phase.context_chunks],
        scored_chunks=[tag(c) for c in phase.scored_chunks],
        fused_candidates=[
            replace(c, point_id=pid(c.point_id), workspace=workspace)
            for c in phase.fused_candidates
        ],
        diversity_dropped_ids=frozenset(pid(i) for i in phase.diversity_dropped_ids),
        relative_cut_ids=frozenset(pid(i) for i in phase.relative_cut_ids),
        leg_ranks={pid(k): v for k, v in phase.leg_ranks.items()},
    )


def best_across_workspaces(
    phases: Sequence[RetrievalPhase], limit: int
) -> tuple[list[RerankedChunk], bool]:
    """The workspaces' passages, best rerank score first (one cross-encoder scored
    them all), cut at ``limit``; a workspace whose passages only clear a weak fallback
    gives none when another's clear its bar. And whether any did (true when there are no
    passages at all: nothing found is not a weak match). A workspace that found nothing
    decides nothing: counted as clearing its bar, it hid the others' closest passages."""

    found = [phase for phase in phases if phase.context_chunks]
    strong = [phase for phase in found if not phase.below_min_score]
    chosen = strong or found
    merged = sorted(
        (chunk for phase in chosen for chunk in phase.context_chunks),
        key=lambda chunk: -chunk.rerank_score,
    )[:limit]
    return merged, bool(strong) or not found


def merge_workspaces(
    phases: Sequence[RetrievalPhase],
    merged: list[RerankedChunk],
    expansion_ms: float,
    *,
    strong: bool,
) -> RetrievalPhase:
    """One question's retrieval across workspaces, from each one's (``phases``, tagged
    by ``in_workspace``), with ``merged`` (``best_across_workspaces``'s, widened) as
    its context."""

    leg_ranks: dict[str, list[int | None]] = {}
    for phase in phases:
        leg_ranks.update(phase.leg_ranks)
    return RetrievalPhase(
        context_chunks=merged,
        fused_candidates=[c for phase in phases for c in phase.fused_candidates],
        scored_chunks=sorted(
            (c for phase in phases for c in phase.scored_chunks), key=lambda c: -c.rerank_score
        ),
        embed_ms=sum(phase.embed_ms for phase in phases),
        search_ms=sum(phase.search_ms for phase in phases),
        rerank_ms=sum(phase.rerank_ms for phase in phases),
        rerank_wait_ms=sum(phase.rerank_wait_ms for phase in phases),
        query_expansion_ms=max((phase.query_expansion_ms for phase in phases), default=0.0),
        context_expansion_ms=expansion_ms,
        diversity_dropped_ids=frozenset().union(*(p.diversity_dropped_ids for p in phases)),
        relative_cut_ids=frozenset().union(*(p.relative_cut_ids for p in phases)),
        query_variants=phases[0].query_variants if phases else [],
        below_min_score=not strong,
        leg_ranks=leg_ranks,
    )
