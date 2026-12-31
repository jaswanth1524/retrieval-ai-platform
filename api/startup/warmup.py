"""Loading the models before the first question: embedder, reranker, tokenizer and LLM."""

from __future__ import annotations

import logging
import threading
import time
from collections.abc import Callable, Sequence
from concurrent.futures import ThreadPoolExecutor
from typing import Protocol

from api.dependencies import (
    get_embedding_provider,
    get_reranker,
    get_token_counter,
)
from api.embeddings import EmbeddedText
from api.llm import (
    GenerationConfigError,
    completion_model_and_kwargs,
    preload_ollama_model,
    remember_ollama_window,
)
from api.llm_http import warm_litellm
from api.model_health import ModelHealth, ModelState
from api.qdrant_schema import check_dense_dimension
from api.settings import AppSettings

logger = logging.getLogger(__name__)


class WarmupEmbeddingProvider(Protocol):
    """Minimal embedding surface the warmup step needs."""

    def embed_texts(self, texts: Sequence[str]) -> list[EmbeddedText]: ...


class WarmupReranker(Protocol):
    """Minimal reranker surface the warmup step needs."""

    def score(self, query: str, documents: Sequence[str]) -> list[float]: ...


class WarmupTokenCounter(Protocol):
    """Minimal token-counter surface the warmup step needs."""

    def count(self, text: str) -> int: ...


def run_model_warmup(
    embedding_provider: WarmupEmbeddingProvider | None,
    reranker: WarmupReranker | None,
    token_counter: WarmupTokenCounter | None = None,
    settings: AppSettings | None = None,
) -> dict[str, ModelState]:
    """Force the lazy-loaded models to load once, logging duration or failure; each
    warmed model's state (``api/model_health.py``).

    Both models are constructed with ``lazy_load=True``, so the real download/load
    cost is paid on first use, not at construction — this runs that first use at boot
    instead of on a user's first request. The chunking tokenizer is a separate fetch
    (the first upload paid it otherwise). All three load concurrently, and each
    failure is logged on its own so one bad model name doesn't leave the others cold.
    Deliberately never raises: a warmup failure (e.g. a transient network blip
    fetching a model) must not prevent the app from starting and serving requests that
    might succeed once the model is retried lazily; it only means the
    misconfiguration is now visible in the startup log instead of silently deferred.
    """

    def warm_embedding() -> None:
        assert embedding_provider is not None
        embedded = embedding_provider.embed_texts(["warmup"])
        # A wrong QDRANT_DENSE_VECTOR_SIZE named at boot, not at the first upload.
        if settings is not None:
            check_dense_dimension(len(embedded[0].dense), settings)

    tasks: dict[str, Callable[[], object]] = {}
    if embedding_provider is not None:
        tasks["embedding"] = warm_embedding
    if reranker is not None:
        tasks["reranker"] = lambda: reranker.score("warmup", ["warmup"])
    if token_counter is not None:
        tasks["tokenizer"] = lambda: token_counter.count("warmup")
    if not tasks:
        return {}

    start = time.monotonic()
    failed = False
    states: dict[str, ModelState] = {}
    with ThreadPoolExecutor(max_workers=len(tasks), thread_name_prefix="docrag-warmup") as pool:
        futures = {name: pool.submit(task) for name, task in tasks.items()}
    for name, future in futures.items():
        exc = future.exception()
        states[name] = "ok" if exc is None else "failed"
        if exc is not None:
            failed = True
            logger.error(
                "Model warmup failed for the %s — this will resurface as an error on the "
                "first real request instead. Check DENSE_EMBEDDING_MODEL/"
                "SPARSE_EMBEDDING_MODEL/RERANKER_MODEL.",
                name,
                exc_info=exc,
            )
    # The HF tokenizer falls back to the heuristic counter instead of raising.
    if token_counter is not None and getattr(token_counter, "mode", None) == "heuristic":
        states["tokenizer"] = "fallback"
    if not failed:
        logger.info("Model warmup completed in %.1fs", time.monotonic() - start)
    return states


def warm_models(
    settings: AppSettings, names: frozenset[str] | None = None
) -> dict[str, ModelState]:
    """Build and warm the models (``names`` only, when given). A model that can't even
    be constructed counts as failed."""

    def wanted(name: str) -> bool:
        return names is None or name in names

    embedding = (
        _build_for_warmup("embedding models", get_embedding_provider)
        if wanted("embedding")
        else None
    )
    reranker = _build_for_warmup("reranker", get_reranker) if wanted("reranker") else None
    token_counter = get_token_counter() if wanted("tokenizer") else None
    states = run_model_warmup(embedding, reranker, token_counter, settings)
    if wanted("embedding") and embedding is None:
        states["embedding"] = "failed"
    if wanted("reranker") and reranker is None:
        states["reranker"] = "failed"
    return states


def start_llm_preload(
    settings: AppSettings, health: ModelHealth | None = None
) -> threading.Thread | None:
    """With LLM_PROVIDER=ollama, load the model in Ollama on a background thread; the
    thread started, if any. Startup never waits for it, and a failure (Ollama still
    starting, the model still being pulled) is only logged — the first question loads
    it then; a success shows as ``llm: ok`` in readiness."""

    if settings.llm_provider.lower().strip() != "ollama":
        return None

    if health is not None:
        health.record({"llm": "warming"})

    def preload() -> None:
        start = time.monotonic()
        try:
            preload_ollama_model(settings)
            remember_ollama_window(settings)
        except Exception:  # noqa: BLE001 - logged; the first question loads it instead
            if health is not None:
                health.forget(frozenset({"llm"}))
            logger.warning(
                "Could not have Ollama load %s at startup; the first question will load it.",
                settings.llm_model,
                exc_info=True,
            )
            # Not recorded as "failed": nothing retries a preload, so readiness (and the
            # UI's banner) would say so long after questions load the model themselves.
            # Readiness's generation_provider already says whether Ollama answers.
            return
        logger.info("Ollama loaded %s in %.1fs.", settings.llm_model, time.monotonic() - start)
        if health is not None:
            health.record({"llm": "ok"})

    thread = threading.Thread(target=preload, name="docrag-llm-preload", daemon=True)
    thread.start()
    return thread


def start_process_warmup(settings: AppSettings) -> threading.Thread:
    """With WARMUP_MODELS: start the parse forkserver and run LiteLLM's first-call
    setup on a background thread, so the first upload and the first question after boot
    don't pay for them (1-3 s and ~75 ms). Nothing is sent anywhere; never raises."""

    def warm() -> None:
        from api.parse_isolation import start_parse_server

        start = time.monotonic()
        start_parse_server(settings)
        try:
            model, _ = completion_model_and_kwargs(settings)
        except GenerationConfigError:
            model = ""
        if model:
            warm_litellm(model)
        logger.info("Parse server and LiteLLM warmed in %.1fs.", time.monotonic() - start)

    thread = threading.Thread(target=warm, name="docrag-process-warmup", daemon=True)
    thread.start()
    return thread


# What ``warm_models`` loads, reported "warming" while a background warmup runs.
WARMED_MODELS = ("embedding", "reranker", "tokenizer")


def start_background_warmup(settings: AppSettings, health: ModelHealth) -> threading.Thread:
    """WARMUP_IN_BACKGROUND: warm the models on a thread (then the LLM's preload, with
    WARMUP_LLM), each "warming" in ``health`` until it is done; the thread started."""

    health.record(dict.fromkeys(WARMED_MODELS, "warming"))

    def warm() -> None:
        results: dict[str, ModelState] = {}
        try:
            results = warm_models(settings)
        except Exception:  # noqa: BLE001 - warmup never raises; unnamed models count failed
            logger.exception("The background model warmup failed.")
        health.finish_warming(results)
        if settings.warmup_llm:
            start_llm_preload(settings, health)

    thread = threading.Thread(target=warm, name="docrag-warmup", daemon=True)
    thread.start()
    return thread


def _build_for_warmup[T](name: str, factory: Callable[[], T]) -> T | None:
    """Construct one warmup model, logging instead of raising (a misspelled model name
    must not stop the app from booting — the same error reaches the first request)."""

    try:
        return factory()
    except Exception:  # noqa: BLE001 - warmup never raises, see run_model_warmup
        logger.error(
            "Could not construct the %s for warmup; check DENSE_EMBEDDING_MODEL/"
            "SPARSE_EMBEDDING_MODEL/RERANKER_MODEL.",
            name,
            exc_info=True,
        )
        return None
