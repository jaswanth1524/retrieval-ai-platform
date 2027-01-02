"""Shared test fixtures.

Guards test isolation against a real developer ``.env``. Two separate leak paths exist:

1. ``AppSettings`` itself reads ``.env`` (see ``api/settings.py``'s ``env_file=".env"``) —
   ``tests/factories.py:make_test_settings`` (behind every ``make_settings()`` helper)
   passes ``_env_file=None`` to disable this.
2. ``litellm`` calls ``dotenv.load_dotenv()`` at import time (``litellm/__init__.py``),
   which copies real ``.env`` values into the actual process ``os.environ`` as a side
   effect. ``_env_file=None`` does NOT protect against this — pydantic-settings always
   reads real environment variables regardless of the ``env_file`` setting, and by the
   time any test runs, ``api.main`` (imported transitively by most test modules) has
   already imported ``litellm``, which has already polluted ``os.environ``.

This autouse fixture clears every environment variable ``AppSettings`` could read before
each test, so neither leak path can reach a test's settings even if litellm (or anything
else) has already copied ``.env`` into the process environment.

A third path: ``api.main`` (``create_app``, the lifespan) calls the cached
``get_app_settings()`` directly, which dependency overrides don't reach, and that plain
``AppSettings()`` read the developer's ``.env`` (a ``WARMUP_MODELS=true`` there loaded
the real models in every HTTP test). ``.env`` is switched off for every instance here.

LiteLLM also fetches its model price map from GitHub at import unless
``LITELLM_LOCAL_MODEL_COST_MAP`` is set: tests then depended on the network and on
that day's remote file. It is set before anything imports litellm.
"""

from __future__ import annotations

import os

os.environ.setdefault("LITELLM_LOCAL_MODEL_COST_MAP", "True")
# No process lock in ./data (the developer's own server may hold it). Set here, not only
# per test: a helper's ``monkeypatch.undo()`` reverts what the fixtures below set.
os.environ["PROCESS_LOCK_PATH"] = ""

import gc  # noqa: E402 - after the environment above, before litellm loads
import logging  # noqa: E402
from collections.abc import Generator  # noqa: E402

import fastapi.dependencies.models  # noqa: E402
import pytest  # noqa: E402

from api.dependencies import clear_dependency_caches, get_app_settings  # noqa: E402
from api.ingestion import ingest_sequencer  # noqa: E402
from api.settings import AppSettings  # noqa: E402
from tests.factories import let_indexing_finish  # noqa: E402

_SETTINGS_ENV_VARS = tuple(name.upper() for name in AppSettings.model_fields)

# FastAPI's process-wide caches of what kind of callable a handler is (since 0.168).
FASTAPI_CALL_CACHES = [
    value for value in vars(fastapi.dependencies.models).values() if hasattr(value, "cache_clear")
]


def pytest_collection_finish() -> None:
    """The imported modules and collected tests live to the end of the run: keep the
    garbage collector from walking their half a million objects on every full pass."""

    gc.collect()
    gc.freeze()


@pytest.fixture(autouse=True)
def _release_the_tests_apps() -> Generator[None]:
    """Those caches keep every handler they saw, and a handler's closure its app: each
    test's app, settings and in-memory Qdrant stayed alive to the end of the run (1.8 GB,
    walked by the garbage collector again and again)."""

    yield
    for cached in FASTAPI_CALL_CACHES:
        cached.cache_clear()


@pytest.fixture(autouse=True)
def _isolate_app_settings_env(monkeypatch: pytest.MonkeyPatch) -> Generator[None]:
    """Clear AppSettings-relevant environment variables for the duration of each test."""

    for env_var in _SETTINGS_ENV_VARS:
        monkeypatch.delenv(env_var, raising=False)
    # Parse in the test process: tests patch the parsers (api.parsers.pdf.PdfReader...),
    # which a child process would not see. tests/test_parse_isolation.py covers the
    # child-process path with its own settings.
    monkeypatch.setenv("PARSE_TIMEOUT_SECONDS", "0")
    # The prompt cache (on by default) would reuse a reply between two asks of one
    # test; tests that count calls or stages expect the model asked each time. Tests of
    # the cache turn it on themselves.
    monkeypatch.setenv("PROMPT_CACHE_SIZE", "0")
    # No process lock in ./data: tests open several apps at once, and the developer's
    # own server may be running. tests/test_process_lock.py turns it on.
    monkeypatch.setenv("PROCESS_LOCK_PATH", "")
    # The test clients' made-up host names (Starlette's "testserver", httpx base URLs):
    # the cross-site guard refuses a name it doesn't know. tests/test_cross_site_guard.py
    # covers the guard with its own settings.
    monkeypatch.setenv("ALLOWED_HOSTS", '["testserver", "test", "docrag", "docrag.test", "x"]')
    yield


@pytest.fixture(autouse=True)
def _settings_without_dotenv(monkeypatch: pytest.MonkeyPatch) -> Generator[None]:
    """Make every ``AppSettings()`` ignore ``.env``, not only ``make_test_settings``.

    pydantic-settings reads ``model_config["env_file"]`` at construction, so this
    covers the cached ``get_app_settings()`` that ``create_app`` and the lifespan call.
    """

    monkeypatch.setitem(AppSettings.model_config, "env_file", None)
    # /health/ready reuses its answer for a second; tests that change what it probes
    # between two calls expect each read fresh (tests of the cache set it themselves).
    import api.routes.ops

    monkeypatch.setattr(api.routes.ops, "READINESS_CACHE_SECONDS", 0.0)
    get_app_settings.cache_clear()
    yield
    get_app_settings.cache_clear()


@pytest.fixture
def fresh_caches() -> Generator[None]:
    """The process-wide collaborators (api.dependencies) made anew for this test, and
    dropped after it."""

    clear_dependency_caches()
    yield
    clear_dependency_caches()


@pytest.fixture(autouse=True)
def _background_imports_open() -> None:
    """An app's lifespan exit shuts the import pools for good (until the next start):
    a test that runs without a lifespan after one that ran it still imports."""

    from api.imports import reopen
    from api.sitemap import reopen_imports

    reopen()
    reopen_imports()


@pytest.fixture(autouse=True)
def _no_ingest_left_running() -> None:
    """What is being indexed is process-wide, by name: an "a.txt" that the test before
    left on a worker thread made this test's own count as busy. What a stand-in executor
    never ran is forgotten: waiting for that would be in vain."""

    let_indexing_finish()
    ingest_sequencer._in_flight.clear()  # noqa: SLF001


@pytest.fixture(autouse=True)
def _cli_cache_in_a_temp_directory(
    monkeypatch: pytest.MonkeyPatch, tmp_path_factory: pytest.TempPathFactory
) -> None:
    """``docrag sync`` remembers file hashes under the user's cache directory: never the
    developer's own."""

    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path_factory.mktemp("cache")))


@pytest.fixture(autouse=True)
def _no_ollama_model_lookup(monkeypatch: pytest.MonkeyPatch) -> None:
    """The settings check asks Ollama which models it has: never the developer's own
    (a test that wants an answer passes ``ollama_models=``)."""

    monkeypatch.setattr("api.doctor._ollama_models", lambda settings: None)
    monkeypatch.setattr("api.doctor._ollama_loaded", lambda settings: None)


@pytest.fixture(autouse=True)
def _no_ollama_preload(monkeypatch: pytest.MonkeyPatch) -> None:
    """A test app started with WARMUP_MODELS preloads the LLM too (WARMUP_LLM is on by
    default): on a machine running Ollama that loaded the developer's real model, 23 GB
    of it, for OLLAMA_KEEP_ALIVE on every run. ``api.llm``'s own function is untouched,
    and a test of the preload patches this name itself."""

    monkeypatch.setattr("api.startup.warmup.preload_ollama_model", lambda settings: None)
    monkeypatch.setattr("api.startup.warmup.remember_ollama_window", lambda settings: None)


@pytest.fixture(autouse=True)
def _fresh_llm_process_state() -> Generator[None]:
    """Each test starts with no measured prompt-read rate and free Ollama slots.

    Both are process-wide in ``api.llm``: a test that left a stream unclosed would
    otherwise hold the slot every later Ollama test waits on.
    """

    from api import citations, llm

    def reset() -> None:
        llm._slots.clear()
        llm._waiting.clear()
        llm._measured_rates.clear()
        llm._slow_samples.clear()
        llm._smaller_windows.clear()
        llm._usage_refused.clear()
        from api import pipeline

        pipeline.condense_memo.clear()
        from api import prompt_cache

        prompt_cache.reset_shared_prompt_cache()
        from api import ingestion

        ingestion._embed_rate = None  # the preview's estimate, measured by any ingest
        from api import imports

        with imports._lock:
            imports._imports.clear()
        # Memoized span matching: results depend on constants tests patch.
        citations._span_index.cache_clear()
        citations._backfill.cache_clear()
        llm._held.__dict__.clear()  # the slots this (the test's) thread holds

    reset()
    yield
    reset()


@pytest.fixture(autouse=True)
def _drop_log_handlers_added_by_the_test() -> Generator[None]:
    """Remove the ``api``/``eval`` log handlers a test attached, when it ends.

    ``create_app`` configures logging, which binds a StreamHandler to the ``sys.stderr``
    of that moment — pytest's capture stream for the running test. Left in place, every
    later test that logged wrote to that closed stream ("Logging error ... I/O operation
    on closed file" in the output).
    """

    loggers = [logging.getLogger(name) for name in ("api", "eval")]
    before = {logger.name: list(logger.handlers) for logger in loggers}
    yield
    for logger in loggers:
        for handler in logger.handlers[:]:
            if handler not in before[logger.name]:
                logger.removeHandler(handler)
                handler.close()


from tests import dependant_memo, local_qdrant_lock  # noqa: E402

dependant_memo.install()
local_qdrant_lock.install()
