"""The HTTP client LiteLLM's OpenAI-protocol calls share, and a no-network warm call.

LiteLLM's own httpx clients keep an idle connection for httpx's default 5 s, so a
question asked more than 5 s after the last LLM call paid DNS, TCP and TLS again before
its first token (OpenAI and OPENAI_COMPATIBLE). One shared client keeps the connection
for ``KEEPALIVE_SECONDS``. It also stops LLM_PROVIDER=openai_compatible building a
connection pool per call: LiteLLM keys its OpenAI client cache on the timeout, which
differs with every prompt for a local server (``llm.request_timeout_seconds``).
"""

from __future__ import annotations

import logging
import threading
import time

import httpx
import litellm
from litellm.llms.custom_httpx.http_handler import get_ssl_configuration

logger = logging.getLogger(__name__)

# Longer than a typical pause between questions; providers close idle connections
# themselves after a minute or more, and a closed one is simply opened again.
KEEPALIVE_SECONDS = 90.0

_installed: httpx.Client | None = None
_lock = threading.Lock()


def install_llm_http_client() -> httpx.Client | None:
    """Give LiteLLM one long-lived client for OpenAI-protocol calls; the client set, or
    None when someone else (an embedding app, a test) already set one — theirs stays."""

    global _installed
    with _lock:
        current = litellm.client_session
        if current is not None and current is not _installed:
            return None
        if _installed is None or _installed.is_closed:
            # The same TLS settings LiteLLM uses itself (SSL_VERIFY, SSL_CERT_FILE,
            # certifi); proxies come from the environment as before (trust_env).
            _installed = httpx.Client(
                verify=get_ssl_configuration(),
                follow_redirects=True,
                limits=httpx.Limits(keepalive_expiry=KEEPALIVE_SECONDS),
            )
        litellm.client_session = _installed
        return _installed


def uninstall_llm_http_client() -> None:
    """Close the shared client (at shutdown) if it is still the one LiteLLM uses."""

    global _installed
    with _lock:
        if _installed is None:
            return
        if litellm.client_session is _installed:
            litellm.client_session = None
        _installed.close()
        _installed = None


def warm_litellm(model: str) -> None:
    """Run LiteLLM's first-call setup (lazy imports, provider config, the stream
    wrapper) with a mocked response — no request leaves the process. The first
    question otherwise pays ~75 ms for it. Never raises."""

    start = time.monotonic()
    try:
        response = litellm.completion(
            model=model,
            messages=[{"role": "user", "content": "warmup"}],
            mock_response="ok",
            stream=True,
        )
        for _ in response:
            pass
    except Exception:  # noqa: BLE001 - only a warmup; the first question does it instead
        logger.debug("LiteLLM warmup failed.", exc_info=True)
        return
    logger.debug("LiteLLM warmed in %.0f ms.", (time.monotonic() - start) * 1000)
