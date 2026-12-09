"""Reading passages back off the index for checks on an answer: which cited passages a
document still holds, the whole passages an answer cites, and a passage's text with its
neighbours as a prompt had it.

Plain functions over a ``VectorRepository``; ``PipelineCore`` (``api/pipeline_core.py``)
calls them with its repository, its settings per workspace and the passages its own
prompt carried. Moved out of ``pipeline_core.py`` (pass 34).
"""

from __future__ import annotations

import logging
from collections.abc import Callable, Mapping, Sequence
from dataclasses import replace

from api.citations import SourceCitation
from api.context_expansion import expand_with_neighbors
from api.repository import PassageFilter, VectorRepository
from api.reranking import RerankedChunk
from api.settings import AppSettings

# Logs as api.pipeline, where this code lived, so existing log filters still match.
logger = logging.getLogger("api.pipeline")

# The passage a request's own prompt carried, by workspace and chunk id (None: unknown).
PromptPassage = Callable[[str | None, str], RerankedChunk | None]
# A workspace's settings (None: the request's own).
SettingsIn = Callable[[str | None], AppSettings]


def stored_chunk(payload: Mapping[str, object], filename: str) -> RerankedChunk | None:
    """A stored point's payload as a passage to check an answer against."""

    text, chunk_id = payload.get("text"), payload.get("chunk_id")
    if not isinstance(text, str) or not isinstance(chunk_id, str):
        return None

    def number(key: str) -> int | None:
        value = payload.get(key)
        return value if isinstance(value, int) and not isinstance(value, bool) else None

    section = payload.get("section")
    return RerankedChunk(
        point_id=chunk_id,
        filename=filename,
        page=number("page") or 0,
        section=section if isinstance(section, str) else "",
        chunk_id=chunk_id,
        text=text,
        retrieval_score=0.0,
        rerank_score=0.0,
        chunk_ordinal=number("chunk_ordinal"),
        page_end=number("page_end"),
    )


def passages_now(
    repository: VectorRepository, settings: AppSettings, filename: str, chunk_ids: Sequence[str]
) -> tuple[bool, dict[str, RerankedChunk]]:
    """Whether ``filename`` is indexed now, and which of ``chunk_ids`` it still holds
    (a chunk id is its text's hash: one present reads as it did)."""

    if filename not in repository.filename_metadata(settings):
        return False, {}
    found: dict[str, RerankedChunk] = {}
    for payload in repository.chunks_for_filename(
        settings, filename, PassageFilter(chunk_ids=tuple(chunk_ids))
    ):
        chunk_id = str(payload.get("chunk_id"))
        ordinal = payload.get("chunk_ordinal")
        found[chunk_id] = RerankedChunk(
            point_id=chunk_id,
            filename=filename,
            page=int(payload.get("page") or 1),  # type: ignore[call-overload]
            section=str(payload.get("section") or ""),
            chunk_id=chunk_id,
            text=str(payload.get("text") or ""),
            retrieval_score=0.0,
            rerank_score=0.0,
            chunk_ordinal=ordinal if isinstance(ordinal, int) else None,
        )
    return True, found


def passages_now_of(
    repository: VectorRepository, settings: AppSettings, by_file: Mapping[str, Sequence[str]]
) -> dict[str, tuple[bool, dict[str, RerankedChunk]]]:
    """``passages_now`` for several documents with two reads in all (the listing and
    one filtered read of every chunk id), where it was two per document."""

    indexed = repository.filename_metadata(settings)
    payloads = repository.passages_by_chunk_id(
        settings,
        [chunk_id for name, ids in by_file.items() if name in indexed for chunk_id in ids],
    )
    result: dict[str, tuple[bool, dict[str, RerankedChunk]]] = {}
    for name, ids in by_file.items():
        if name not in indexed:
            result[name] = (False, {})
            continue
        found: dict[str, RerankedChunk] = {}
        for chunk_id in ids:
            payload = payloads.get((name, chunk_id))
            chunk = stored_chunk(payload, name) if payload is not None else None
            if chunk is not None:
                found[chunk_id] = replace(chunk, page=chunk.page or 1)
        result[name] = (True, found)
    return result


def cited_passages(
    repository: VectorRepository,
    sources: Sequence[SourceCitation],
    prompt_passage: PromptPassage,
    settings_in: SettingsIn,
) -> dict[str, RerankedChunk]:
    """The whole passages ``sources`` cite, by chunk id, as indexed now (one read per
    workspace). A source's ``text`` is only a 200-character excerpt: the self-check
    held answers against that, so a claim backed past its first lines read as
    unsupported. A passage that can't be read is left out (its excerpt stands in)."""

    wanted: dict[str | None, set[tuple[str, str]]] = {}
    found: dict[str, RerankedChunk] = {}
    for source in sources:
        # The passage this request's prompt had: no read needed.
        known = prompt_passage(source.workspace, source.chunk_id)
        if known is not None and known.filename == source.filename:
            found[source.chunk_id] = known
            continue
        wanted.setdefault(source.workspace, set()).add((source.filename, source.chunk_id))
    # One read per workspace, whichever documents the passages are in.
    for workspace, keys in wanted.items():
        try:
            payloads = repository.passages_by_chunk_id(
                settings_in(workspace), [chunk_id for _, chunk_id in keys]
            )
        except Exception:  # noqa: BLE001 - the excerpt is still a fair reading
            logger.warning("Couldn't read the cited passages.", exc_info=True)
            continue
        for key, payload in payloads.items():
            if key not in keys:
                continue  # the same text in a document the answer didn't cite
            chunk = stored_chunk(payload, key[0])
            if chunk is not None:
                found[chunk.chunk_id] = replace(chunk, workspace=workspace)
    return found


def neighbour_texts(
    repository: VectorRepository,
    chunks: Sequence[RerankedChunk],
    narrow: PassageFilter | None,
    prompt_passage: PromptPassage,
    settings_in: SettingsIn,
) -> list[str]:
    """Each of ``chunks``' text with its neighbours (as a question's prompt would have
    it), read together: one read for the positions of those that have none, then one
    neighbour fetch per file (per workspace). Each is widened as it would be alone; one
    whose neighbours can't be read keeps its own text."""

    texts: list[str | None] = []
    pending: dict[str | None, list[int]] = {}
    for index, chunk in enumerate(chunks):
        known = prompt_passage(chunk.workspace, chunk.chunk_id)
        # Exactly the text this request's prompt gave it (its neighbours, or none
        # when it went in alone), without reading them back.
        texts.append(known.expanded_text or known.text if known is not None else None)
        if known is None:
            pending.setdefault(chunk.workspace, []).append(index)
    for workspace, indexes in pending.items():
        settings = settings_in(workspace)
        group = [chunks[index] for index in indexes]
        try:
            placed = with_ordinals(repository, group, settings)
            wide = expand_with_neighbors(
                [chunk for chunk in placed if chunk.chunk_ordinal is not None],
                repository,
                settings,
                narrow=narrow,
                separately=True,
            )
        except Exception:  # noqa: BLE001 - the passages alone are still a fair reading
            logger.warning(
                "Couldn't read the neighbours of %d passage(s).", len(group), exc_info=True
            )
            continue
        widened = iter(wide)
        for index, chunk in zip(indexes, placed, strict=True):
            if chunk.chunk_ordinal is not None:
                texts[index] = next(widened).expanded_text
    return [text or chunk.text for text, chunk in zip(texts, chunks, strict=True)]


def with_ordinals(
    repository: VectorRepository, chunks: Sequence[RerankedChunk], settings: AppSettings
) -> list[RerankedChunk]:
    """``chunks`` with their positions: those from an answer's sources have none, and
    are read off the index together (left without when it doesn't hold them)."""

    missing = [chunk.chunk_id for chunk in chunks if chunk.chunk_ordinal is None]
    if not missing:
        return list(chunks)
    stored = repository.passages_by_chunk_id(settings, missing)
    placed: list[RerankedChunk] = []
    for chunk in chunks:
        ordinal = (stored.get((chunk.filename, chunk.chunk_id)) or {}).get("chunk_ordinal")
        if chunk.chunk_ordinal is None and isinstance(ordinal, int):
            chunk = replace(chunk, chunk_ordinal=ordinal)
        placed.append(chunk)
    return placed
