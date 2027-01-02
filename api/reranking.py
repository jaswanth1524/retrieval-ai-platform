"""Cross-encoder reranking for fused retrieval candidates."""

from __future__ import annotations

import ctypes
import gc
import hashlib
import logging
import math
import os
import re
import sys
import tempfile
import threading
import time
import weakref
from collections import OrderedDict
from collections.abc import Iterable, Sequence
from dataclasses import dataclass, replace
from typing import Any, Protocol

from fastembed.common.model_description import ModelSource
from fastembed.rerank.cross_encoder import TextCrossEncoder

from api.calculation import Calculation
from api.chunking import sentence_spans
from api.documents import contextual_text
from api.model_files import colocate
from api.retrieval import RetrievalError, RetrievedChunk
from api.settings import AppSettings

logger = logging.getLogger(__name__)


def _sigmoid(x: float) -> float:
    """Numerically stable sigmoid; avoids OverflowError for large-magnitude logits."""

    if x >= 0:
        z = math.exp(-x)
        return 1.0 / (1.0 + z)
    z = math.exp(x)
    return z / (1.0 + z)


class RerankingError(RuntimeError):
    """Raised when cross-encoder reranking fails."""


class CrossEncoderModel(Protocol):
    """Cross-encoder model surface used for reranking."""

    def rerank(
        self,
        query: str,
        documents: Iterable[str],
        batch_size: int = 64,
        **kwargs: Any,
    ) -> Iterable[float]: ...


# Said to the model after a calculation: the passage's rows are a few of those it used.
CALCULATION_NOTE = (
    "It answers the question; the rows below are only examples from the sheet, so don't "
    "count or add them up."
)


@dataclass(frozen=True)
class RegisterRowText:
    """A register's row that fits the question (REGISTER_ANSWERS), on the passage its
    values were read from."""

    # Its values, then how many rows fit and what: "3 contracts end in 2026" stands in no
    # passage.
    values: str
    fits: str
    # What the prompt shows of a passage that only the register brought: the words its
    # values were read from. None for one the search found too, shown as any other.
    excerpt: str | None = None
    # What the register calls the document: its first field's value, or the file's name.
    name: str = ""

    @property
    def text(self) -> str:
        return f"{self.values}. {self.fits}"


@dataclass(frozen=True)
class RerankedChunk:
    """A retrieval candidate after cross-encoder reranking.

    ``expanded_text``, when set by neighbor-context expansion, is what actually goes
    into the generation prompt (small-to-big retrieval) — ``text`` stays the original
    chunk content used for the citation excerpt shown to the user.
    """

    point_id: str
    filename: str
    page: int
    section: str
    chunk_id: str
    text: str
    retrieval_score: float
    rerank_score: float
    chunk_ordinal: int | None = None
    expanded_text: str | None = None
    page_end: int | None = None
    uploaded_at: float | None = None
    doc_date: float | None = None
    # Only for the prompt's source line, and only with the option that asks for it:
    # the pages its neighbour text spans (SOURCE_PAGE_RANGES) and its document's
    # month (SOURCE_DATES_IN_PROMPT).
    context_pages: tuple[int, int] | None = None
    prompt_date: str | None = None
    # Set only on an answer that spans workspaces (QuestionRequest.workspaces): the one
    # this passage is in ("" the default). None: the request's own.
    workspace: str | None = None
    # Its document's tags, from the search hit (ARCHIVED_DOCUMENT_PENALTY reads them).
    tags: tuple[str, ...] = ()
    # A figure worked out over its whole sheet for this question
    # (SPREADSHEET_CALCULATIONS): the prompt says it above the passage.
    calculation: Calculation | None = None
    register_row: RegisterRowText | None = None

    @property
    def searched(self) -> bool:
        """Found by the search, and so scored; not brought by a register alone."""

        return self.register_row is None or self.register_row.excerpt is None

    @property
    def prompt_text(self) -> str:
        """What the answering prompt says under this passage's header, which is also what
        an answer's figures are checked against."""

        text = self.expanded_text if self.expanded_text is not None else self.text
        if self.register_row is not None:
            shown = text if self.register_row.excerpt is None else self.register_row.excerpt
            text = f"{self.register_row.text}\n{shown}"
        if self.calculation is None:
            return text
        return f"{self.calculation.text} {CALCULATION_NOTE}\n{text}"


def within_limit(chunks: Sequence[RerankedChunk], limit: int) -> list[RerankedChunk]:
    """What of an answer's passages MAX_CONTEXT_CHUNKS admits: a register's rows come
    first and on top of it, under their own limit."""

    rows = sum(not chunk.searched for chunk in chunks)
    return list(chunks[: limit + rows])


_custom_model_lock = threading.Lock()

AUTO_ONNX_FILE = "auto"
# Exports "auto" picks per model. Only combinations actually measured against the
# registered export belong here — any other model keeps fastembed's own file.
_AUTO_ONNX_EXPORTS = {
    "jinaai/jina-reranker-v2-base-multilingual": "onnx/model_int8.onnx",
}


def _resolve_model(model: str, onnx_file: str) -> tuple[str, str | None]:
    """``(model_name, cache_dir)`` to load ``model`` with, registering an alternate
    ONNX export when asked.

    fastembed registers exactly one ONNX file per model (jina: fp32 ``onnx/model.onnx``)
    while the model repos also ship quantized exports. A non-empty ``onnx_file``
    registers the same repo under a distinct name pointing at that file, in its own
    cache directory: fastembed treats an existing snapshot of the repo as complete once
    its recorded files verify, so with the fp32 export already cached it never fetched
    the alternate file and failed to load it.
    """

    if onnx_file == AUTO_ONNX_FILE:
        onnx_file = _AUTO_ONNX_EXPORTS.get(model, "")
    if not onnx_file:
        return model, None
    name = f"{model}#{onnx_file}"
    with _custom_model_lock:
        supported = TextCrossEncoder._list_supported_models()
        if name not in {description.model for description in supported}:
            TextCrossEncoder.add_custom_model(
                model=name, sources=ModelSource(hf=model), model_file=onnx_file
            )
    base = os.getenv("FASTEMBED_CACHE_PATH", os.path.join(tempfile.gettempdir(), "fastembed_cache"))
    slug = re.sub(r"[^A-Za-z0-9_.-]+", "_", onnx_file)
    return name, os.path.join(base, "alternate-onnx", slug)


class LocalCrossEncoderReranker:
    """Rerank candidates locally with FastEmbed's TextCrossEncoder."""

    def __init__(
        self,
        settings: AppSettings,
        model: CrossEncoderModel | None = None,
    ) -> None:
        self.settings = settings
        model_name, cache_dir = _resolve_model(settings.reranker_model, settings.reranker_onnx_file)

        def build() -> CrossEncoderModel:
            built = TextCrossEncoder(
                model_name=model_name,
                cache_dir=cache_dir,
                lazy_load=True,
                threads=settings.reranker_threads or None,
            )
            colocate(built)  # see api/model_files.py
            return built

        # Only a model built here can be dropped and built again (RERANKER_IDLE_UNLOAD_SECONDS).
        self._build = build if model is None else None
        self.model = model if model is not None else build()
        # Whether the ONNX session behind self.model has been loaded (lazy_load: by the
        # first score) and not dropped since; when it was last used.
        self._loaded = False
        self._last_used = time.monotonic()
        self._idle_stop = threading.Event()
        # One forward pass at a time. Two concurrent questions each allocating their
        # own activations is how the container got OOM-killed before; serialized, the
        # peak stays at one batch's worth and each pass gets every core.
        self._model_lock = threading.Lock()
        self._cache_size = int(settings.rerank_cache_size)
        self._cache: OrderedDict[tuple[str, bytes], float] = OrderedDict()
        self._cache_lock = threading.Lock()
        # Per thread: each question runs score() on its own thread, and reads back how
        # long *its* call queued behind another question's forward pass.
        self._local = threading.local()
        idle = float(settings.reranker_idle_unload_seconds)
        if idle > 0 and self._build is not None:
            threading.Thread(
                target=_unload_when_idle,
                args=(weakref.ref(self), idle, self._idle_stop),
                name="docrag-reranker-idle",
                daemon=True,
            ).start()

    @property
    def loaded(self) -> bool:
        """Whether the model is in memory (loaded by a score, not dropped since)."""

        return self._loaded

    def unload_if_idle(self, idle_seconds: float) -> bool:
        """Drop the loaded model when unused for ``idle_seconds``; whether it was dropped.

        Never mid-score: it takes the same lock as a forward pass. The next score loads
        the model again (a few seconds, from the files already on disk). A model handed
        in rather than built here is never dropped.
        """

        if self._build is None:
            return False
        if not self._loaded or time.monotonic() - self._last_used < idle_seconds:
            return False
        # Built before taking the lock: constructing the model checks its files (fastembed's
        # download_model, which can reach the Hugging Face Hub), and a question must not
        # wait on that.
        fresh = self._build()
        with self._model_lock:
            if not self._loaded or time.monotonic() - self._last_used < idle_seconds:
                return False  # asked again meanwhile: keep the loaded one
            # The fresh lazy instance in its place: the old ONNX session (and its arena)
            # is freed once nothing references it.
            self.model = fresh
            self._loaded = False
        gc.collect()
        release_free_memory()
        logger.info("Reranker unloaded after %.0fs unused.", idle_seconds)
        return True

    def close(self) -> None:
        """Stop the idle-unload thread (tests; the app's lives as long as the process)."""

        self._idle_stop.set()

    @property
    def last_wait_ms(self) -> float:
        """Time the calling thread's last ``score`` spent waiting for the model lock.

        Kept apart from scoring so a trace can tell "the reranker is slow" from "this
        question queued behind another one": ``rerank_ms`` measures both together.
        """

        return float(getattr(self._local, "wait_ms", 0.0))

    @staticmethod
    def _cache_key(query: str, document: str) -> tuple[str, bytes]:
        return query, hashlib.blake2b(document.encode(), digest_size=16).digest()

    def score(self, query: str, documents: Sequence[str]) -> list[float]:
        """Return cross-encoder scores for query-document pairs, reusing cached pairs."""

        self._local.wait_ms = 0.0
        keys = [self._cache_key(query, document) for document in documents]
        scores: list[float | None] = [None] * len(documents)
        if self._cache_size:
            with self._cache_lock:
                for index, key in enumerate(keys):
                    cached = self._cache.get(key)
                    if cached is not None:
                        self._cache.move_to_end(key)
                        scores[index] = cached
        missing = [index for index, score in enumerate(scores) if score is None]
        if missing:
            fresh = self._score_uncached(query, [documents[index] for index in missing])
            if len(fresh) != len(missing):
                raise RerankingError(
                    f"Reranker score count mismatch: got {len(fresh)}, expected {len(missing)}."
                )
            for index, value in zip(missing, fresh, strict=True):
                scores[index] = value
            if self._cache_size:
                with self._cache_lock:
                    for index, value in zip(missing, fresh, strict=True):
                        self._cache[keys[index]] = value
                        self._cache.move_to_end(keys[index])
                    while len(self._cache) > self._cache_size:
                        self._cache.popitem(last=False)
        return [float(score) for score in scores if score is not None]

    def _score_uncached(self, query: str, documents: Sequence[str]) -> list[float]:
        # Scored shortest first: fastembed pads each batch to its longest pair, so a
        # batch mixing a short tail chunk with full ones paid for the full length on
        # every row (about 22% of rerank time over 50 candidates). Sorting groups similar
        # lengths; the scores go back in input order. The int8 export's scores shift
        # slightly with batch composition either way, so low scorers can trade places. Equal
        # lengths go by their text: in the order the search returned them, the same
        # passages made other batches, and other scores, from one run to the next.
        order = sorted(
            range(len(documents)), key=lambda index: (len(documents[index]), documents[index])
        )
        wait_start = time.monotonic()
        try:
            # The model is constructed with lazy_load=True, so the actual model
            # download/load happens on this first call, not at __init__ — this is
            # the boundary that must translate a load failure into RerankingError.
            with self._model_lock:
                self._local.wait_ms = (time.monotonic() - wait_start) * 1000
                sorted_scores = list(
                    self.model.rerank(
                        query=query,
                        documents=[documents[index] for index in order],
                        batch_size=int(self.settings.reranker_batch_size),
                    )
                )
                self._loaded = True
                self._last_used = time.monotonic()
        except Exception as exc:
            # The cause (often a path or an ONNX runtime message) stays in the log.
            logger.warning("Reranker model failed.", exc_info=True)
            raise RerankingError("Reranker model failed.") from exc
        if len(sorted_scores) != len(documents):
            raise RerankingError(
                f"Reranker score count mismatch: got {len(sorted_scores)}, "
                f"expected {len(documents)}."
            )
        scores = [0.0] * len(documents)
        for position, index in enumerate(order):
            scores[index] = float(sorted_scores[position])
        return scores


def release_free_memory() -> bool:
    """Hand freed heap back to the OS (glibc's ``malloc_trim``); whether it could.

    Dropping the reranker's session frees its memory to the allocator, which kept most of
    it: measured in the Linux image, resident memory fell only 880 -> 548 MB after the
    unload, and to 159 MB (where it started) after a trim. A no-op off glibc.
    """

    # Read as a plain string: mypy treats sys.platform as fixed to the checking host.
    current: str = sys.platform
    if not current.startswith("linux"):
        return False
    try:
        libc = ctypes.CDLL("libc.so.6")
        libc.malloc_trim(0)
    except (OSError, AttributeError):
        return False
    return True


# The idle-unload thread checks at most once a second.
IDLE_CHECK_MIN_SECONDS = 1.0


def _unload_when_idle(
    reranker: weakref.ReferenceType[LocalCrossEncoderReranker],
    idle_seconds: float,
    stop: threading.Event,
) -> None:
    """RERANKER_IDLE_UNLOAD_SECONDS: check a few times per idle period until stopped or
    the reranker is gone."""

    interval = max(IDLE_CHECK_MIN_SECONDS, min(idle_seconds / 4, 60.0))
    while not stop.wait(interval):
        target = reranker()
        if target is None:
            return
        try:
            target.unload_if_idle(idle_seconds)
        except Exception:  # noqa: BLE001 - a failed rebuild must not end the thread
            logger.warning("Could not unload the idle reranker.", exc_info=True)
        del target


class Reranker(Protocol):
    """Reranker surface used by the application pipeline."""

    def score(self, query: str, documents: Sequence[str]) -> list[float]: ...


# The best passages a relative cut always keeps: a two-part question often needs two.
RELATIVE_FLOOR_KEEP = 2


def relative_cut(
    kept: Sequence[RerankedChunk], scored: Sequence[RerankedChunk], floor: float
) -> tuple[list[RerankedChunk], set[str]]:
    """``kept`` minus the passages scoring below ``floor`` of the way from the median
    scored candidate to the best one, always keeping ``RELATIVE_FLOOR_KEEP``; and the
    point ids it cut. Relative, so it reads any cross-encoder's scale the same way.
    """

    if floor <= 0 or len(kept) <= RELATIVE_FLOOR_KEEP or not scored:
        return list(kept), set()
    scores = sorted(chunk.rerank_score for chunk in scored)
    middle = len(scores) // 2
    median = scores[middle] if len(scores) % 2 else (scores[middle - 1] + scores[middle]) / 2
    top = max(scores)
    if top - median <= 1e-9:
        return list(kept), set()
    result: list[RerankedChunk] = []
    cut: set[str] = set()
    for index, chunk in enumerate(kept):
        if index < RELATIVE_FLOOR_KEEP or (chunk.rerank_score - median) / (top - median) >= floor:
            result.append(chunk)
        else:
            cut.add(chunk.point_id)
    return result, cut


@dataclass(frozen=True)
class RerankOutcome:
    """Full result of a rerank pass, for callers that need the dropped candidates too.

    ``scored`` is every candidate actually sent to the cross-encoder, sorted
    descending — including ones later dropped by ``rerank_min_score`` or the
    ``rerank_top_k`` cut. ``kept`` is the survivors: filtered and sliced to
    the top-K.
    """

    scored: list[RerankedChunk]
    kept: list[RerankedChunk]


def best_window(query: str, filename: str, section: str, text: str, cap: int) -> str:
    """``cap`` characters of a passage as the cross-encoder reads it: its
    ``filename › section`` prefix, then the run of the passage that starts at a sentence
    and shares the most content words with ``query`` (the earliest on a tie, so a
    passage nothing in matches reads as with RERANK_PASSAGE_WINDOW=head)."""

    # Imported here: api.citation_checks imports this module (RerankedChunk).
    from api.citation_checks import _content_words

    whole = contextual_text(filename, section, text)
    room = cap - (len(whole) - len(text))
    if len(whole) <= cap or room <= 0:
        return whole[:cap]
    wanted = _content_words(query)
    best_start, best_shared = 0, -1
    for start, _end in sentence_spans(text):
        if start and start + room > len(text):
            # A later window would run past the end: the last full one stands for it.
            start = len(text) - room
        shared = len(wanted & _content_words(text[start : start + room]))
        if shared > best_shared:
            best_start, best_shared = start, shared
        if start + room >= len(text):
            break
    return whole[: len(whole) - len(text)] + text[best_start : best_start + room]


def rerank_candidates_detailed(
    query: str,
    candidates: Sequence[RetrievedChunk],
    reranker: Reranker,
    settings: AppSettings,
) -> RerankOutcome:
    """Rerank the fused top-N candidates, returning both the scored and kept lists.

    ``rerank_score`` is the raw cross-encoder logit sigmoid-normalized to [0, 1] so
    ``rerank_min_score`` is comparable across reranker models. Because the candidate
    list is sorted descending before filtering, dropping everything below the
    threshold and then slicing to ``rerank_top_k`` is equivalent to slicing first and
    filtering after — either way the result is the sorted prefix that clears the bar,
    which may be shorter than ``rerank_top_k`` or empty.

    ``rerank_candidates`` (the settings field, clamped to ``fused_top_n``) controls
    how many of the fused candidates are actually sent through the cross-encoder — the
    reranker is the most expensive retrieval-side stage, so this is the knob for
    trading candidate coverage against latency without touching the fusion spec itself.
    """

    normalized_query = query.strip()
    if not normalized_query:
        raise RetrievalError("Query text is required.")
    if not candidates:
        return RerankOutcome(scored=[], kept=[])

    fused_top_n = int(settings.fused_top_n)
    candidates_considered = min(int(settings.rerank_candidates), fused_top_n)
    rerank_top_k = int(settings.rerank_top_k)
    min_score = float(settings.rerank_min_score)
    candidates_to_score = list(candidates[:candidates_considered])
    # Scored with the same "filename › section" prefix the chunk was embedded with, so
    # the reranker can't discard a match that rested on the document or heading name.
    cap = int(settings.rerank_max_passage_chars)
    documents = [
        contextual_text(candidate.filename, candidate.section, candidate.text)
        for candidate in candidates_to_score
    ]
    if cap and settings.rerank_passage_window == "best":
        documents = [
            best_window(
                normalized_query, candidate.filename, candidate.section, candidate.text, cap
            )
            for candidate in candidates_to_score
        ]
    elif cap:
        documents = [document[:cap] for document in documents]
    scores = reranker.score(normalized_query, documents)

    if len(scores) != len(candidates_to_score):
        raise RerankingError(
            f"Reranker score count mismatch: got {len(scores)}, "
            f"expected {len(candidates_to_score)}."
        )

    reranked = [
        RerankedChunk(
            point_id=candidate.point_id,
            filename=candidate.filename,
            page=candidate.page,
            section=candidate.section,
            chunk_id=candidate.chunk_id,
            text=candidate.text,
            retrieval_score=candidate.score,
            rerank_score=_sigmoid(float(score)),
            chunk_ordinal=candidate.chunk_ordinal,
            page_end=candidate.page_end,
            uploaded_at=candidate.uploaded_at,
            doc_date=candidate.doc_date,
            tags=candidate.tags,
        )
        for candidate, score in zip(candidates_to_score, scores, strict=True)
    ]
    sorted_chunks = sorted(
        reranked,
        key=lambda chunk: (-chunk.rerank_score, -chunk.retrieval_score, chunk.chunk_id),
    )
    filtered = [chunk for chunk in sorted_chunks if chunk.rerank_score >= min_score]
    return RerankOutcome(scored=sorted_chunks, kept=filtered[:rerank_top_k])


def blended_when_unsure(
    outcome: RerankOutcome,
    dense_ranks: dict[str, int],
    settings: AppSettings,
) -> RerankOutcome:
    """``outcome`` reordered by its rerank position blended with each candidate's
    ``dense_ranks`` (point id -> 1-based rank on the dense search) when its best score is
    under RERANK_DENSE_BLEND_BELOW; as it is otherwise, or with RERANK_DENSE_BLEND 0.
    ``kept`` is recomputed from the new order (the floor and top-K as before); scores
    are untouched, so ``scored`` is no longer by score only when blended."""

    weight = float(settings.rerank_dense_blend)
    if weight <= 0 or not outcome.scored or not dense_ranks:
        return outcome
    if max(chunk.rerank_score for chunk in outcome.scored) >= float(
        settings.rerank_dense_blend_below
    ):
        return outcome
    k = int(settings.rrf_k)
    # A candidate the dense search didn't return (the sparse leg found it) ranks after
    # every one it did.
    unranked = int(settings.dense_retrieval_limit) + len(outcome.scored) + 1

    def blended(item: tuple[int, RerankedChunk]) -> float:
        position, chunk = item
        dense = dense_ranks.get(chunk.point_id, unranked) - 1
        return (1 - weight) / (k + position) + weight / (k + dense)

    ordered = [chunk for _, chunk in sorted(enumerate(outcome.scored), key=blended, reverse=True)]
    min_score = float(settings.rerank_min_score)
    kept = [chunk for chunk in ordered if chunk.rerank_score >= min_score]
    return replace(outcome, scored=ordered, kept=kept[: int(settings.rerank_top_k)])
