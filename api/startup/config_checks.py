"""What the startup log and NOTIFY_URL say about settings that will not work as they are."""

from __future__ import annotations

import logging

from api.doctor import diagnose
from api.llm import (
    GenerationConfigError,
    completion_model_and_kwargs,
)
from api.notify import notify
from api.settings import AppSettings

logger = logging.getLogger(__name__)


# The largest reranker_batch_size with a measured peak (2.66 GB over 50 candidates of
# ~448 tokens) equal to the loaded-model baseline — i.e. the point past which scoring
# starts costing memory on top of just having the model resident. See the field's
# docstring in api/settings.py for the full 8 / 16 / 50 -> 2.66 / 3.53 / 6.33 GB ladder.
MEASURED_SAFE_RERANKER_BATCH_SIZE = 8


def warn_on_unconfigured_provider(settings: AppSettings) -> None:
    """Log at startup when the default LLM provider can't be used as configured
    (``LLM_PROVIDER=openai`` with no key, an OpenAI-compatible server with no URL).

    A warning, not a refusal: upload, indexing and passage search never need the LLM,
    and another provider may still be picked per question. Unwarned, the first sign was
    every question failing.
    """

    try:
        completion_model_and_kwargs(settings)
    except GenerationConfigError as exc:
        logger.warning("Questions will fail until this is fixed: %s", exc)


def warn_on_risky_reranker_config(settings: AppSettings) -> None:
    """Log a startup warning for reranker batch settings that have OOM-killed before.

    Warnings, not validation errors, and deliberately so: peak reranker memory is
    absolute (see MEASURED_SAFE_RERANKER_BATCH_SIZE), but how much memory is *available*
    is deployment-specific — a 64 GB host is entitled to batch 50, and refusing to boot
    there would be wrong. What an operator actually lacks is the signal, since the config
    looks reasonable field-by-field and the failure only shows up as exit 137 partway
    through the first whole-corpus question.
    """

    batch_size = int(settings.reranker_batch_size)
    candidates = int(settings.rerank_candidates)

    if batch_size > MEASURED_SAFE_RERANKER_BATCH_SIZE:
        logger.warning(
            "RERANKER_BATCH_SIZE=%d exceeds the measured-safe %d. Peak reranker memory "
            "scales with this value alone (measured over 50 candidates of ~448 tokens: "
            "8 -> 2.66 GB, 16 -> 3.53 GB, 50 -> 6.33 GB) and 6.33 GB OOM-kills a default "
            "~6 GB Docker Desktop. Latency is flat across the range, so this buys no "
            "speed — confirm the container has the headroom.",
            batch_size,
            MEASURED_SAFE_RERANKER_BATCH_SIZE,
        )

    if batch_size > candidates:
        logger.warning(
            "RERANKER_BATCH_SIZE=%d exceeds RERANK_CANDIDATES=%d, so batching is a no-op "
            "— every pair goes through the cross-encoder in one forward pass. Lower the "
            "batch size to at most %d.",
            batch_size,
            candidates,
            candidates,
        )


def warn_on_open_host_check(settings: AppSettings) -> None:
    """Log at startup when ALLOWED_HOSTS=["*"] lets any Host name through: the guard's
    DNS-rebinding check is then off (a page on the attacker's name, rebound to this
    address, reads as this server's own)."""

    if settings.cross_site_guard and "*" in {name.strip() for name in settings.allowed_hosts}:
        logger.warning(
            'ALLOWED_HOSTS=["*"] accepts any host name, which turns off DNS-rebinding '
            "protection: a web page can read this server through a name it controls. List "
            "the names this server is reached by instead."
        )


def warn_on_small_parse_memory_for_ocr(settings: AppSettings) -> None:
    """Log at startup when OCR is installed but PARSE_MEMORY_LIMIT_MB leaves it too
    little address space to read a scanned page."""

    from api.parse_isolation import OCR_PARSE_MEMORY_MB
    from api.parsers.image import ocr_available

    limit = int(settings.parse_memory_limit_mb)
    if 0 < limit < OCR_PARSE_MEMORY_MB and settings.parse_timeout_seconds and ocr_available():
        logger.warning(
            "PARSE_MEMORY_LIMIT_MB=%d is below the %d MB OCR needs: scanned pages and "
            "images will fail to parse. Raise it to %d (or 0 for no cap).",
            limit,
            OCR_PARSE_MEMORY_MB,
            OCR_PARSE_MEMORY_MB,
        )


def notify_config_warnings(settings: AppSettings) -> None:
    """Tell the operator (NOTIFY_URL) what the settings check warns about at startup."""

    try:
        warnings = [f for f in diagnose(settings) if f.level == "warning"]
    except Exception:  # noqa: BLE001 - advice only
        logger.warning("The startup settings check failed.", exc_info=True)
        return
    if warnings:
        notify(
            "config_warning",
            "; ".join(f"{finding.subject}: {finding.message}" for finding in warnings[:5]),
        )
