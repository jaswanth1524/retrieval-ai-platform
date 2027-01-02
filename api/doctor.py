"""Risky configurations, found (``GET /admin/doctor``, ``docrag doctor``). A report only.

Each check looks at settings, the machine, or the index, and says what is at risk and
what to change: backups that hold nothing to restore, or that sit on the disk they
back up; a disk nearly full; a memory budget the models and the ingest backlog can
exceed; an open server; settings that can't work together. A finding is advice — the
server runs either way.
"""

from __future__ import annotations

import ipaddress
import os
import shutil
import tempfile
import time
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

import httpx

from api.keys import KeyGrant
from api.llm import loaded_ollama_model
from api.parse_isolation import OCR_PARSE_MEMORY_MB
from api.parsers.image import ocr_available
from api.parsers.ocr_text import ocr_install_hint
from api.provider_health import is_pulled
from api.repository import IndexSize
from api.settings import AppSettings
from api.settings_unused import unused_settings
from api.storage import enabled_store_directories

# What the models hold resident, measured (docs/history/PASSES.md: the int8 reranker peaks around
# 1.4 GB, fp32 2.7 GB; the embedders add ~0.5 GB).
_MODELS_BYTES_INT8 = 2 * 1024**3
_MODELS_BYTES_FP32 = 3_300 * 1024**2
# A parsed document and its vectors take several times its upload size.
_INGEST_EXPANSION = 4
_LOW_DISK_BYTES = 1024**3
_LOW_DISK_SHARE = 0.05
# Longest temp directory path the forkserver's socket (pymp-*/listener-*, ~40 more
# characters) still fits under the Unix socket path limit with.
_TEMP_PATH_MAX = 60
# A document past this many passages ties up an ingest worker for a long time and makes
# a summary sample it.
LARGE_DOCUMENT_CHUNKS = 20_000


@dataclass(frozen=True)
class Finding:
    # "warning" (something will go wrong, or is at risk) or "note" (worth knowing).
    level: str
    # The setting or resource it is about.
    subject: str
    message: str


def _check_bucket(settings: AppSettings) -> str | None:
    from api.s3_source import check_bucket

    return check_bucket(settings)


def _check_mailbox(settings: AppSettings) -> str | None:
    from api.imap_source import check_mailbox

    return check_mailbox(settings)


def _memory_limit() -> int | None:
    """The cgroup's memory limit (a container), else the machine's memory; None when
    neither can be read."""

    for path in ("/sys/fs/cgroup/memory.max", "/sys/fs/cgroup/memory/memory.limit_in_bytes"):
        try:
            raw = Path(path).read_text(encoding="utf-8").strip()
        except OSError:
            continue
        if raw.isdigit() and int(raw) < 1 << 60:
            return int(raw)
    try:
        return int(os.sysconf("SC_PAGE_SIZE")) * int(os.sysconf("SC_PHYS_PAGES"))
    except (ValueError, OSError, AttributeError):
        return None


def _ollama_models(settings: AppSettings) -> list[str] | None:
    """The models Ollama has, or None when it can't be asked (readiness reports that)."""

    try:
        response = httpx.get(f"{settings.ollama_base_url.rstrip('/')}/api/tags", timeout=2.0)
        response.raise_for_status()
        return [str(model.get("name", "")) for model in response.json().get("models", [])]
    except (httpx.HTTPError, ValueError, AttributeError, TypeError):
        return None


# Between these a loaded context window is neither too small for a full prompt with the
# default settings (about 8,700 tokens before any history) nor mostly unused memory.
_SMALL_CONTEXT = 9_000
_LARGE_CONTEXT = 32_768


_ollama_loaded = loaded_ollama_model


def _context_finding(context: int, size: int) -> Finding | None:
    """What a window Ollama chose itself (OLLAMA_NUM_CTX=0) costs or cuts off."""

    if context > _LARGE_CONTEXT:
        return Finding(
            "warning",
            "OLLAMA_NUM_CTX",
            f"Ollama holds the model with a {context:,}-token context window "
            f"({size / 1e9:.0f} GB), far more than a prompt here needs: the memory is "
            "reserved whether used or not. Set OLLAMA_NUM_CTX=16384, or lower Ollama's own "
            "OLLAMA_CONTEXT_LENGTH.",
        )
    if context < _SMALL_CONTEXT:
        return Finding(
            "warning",
            "OLLAMA_NUM_CTX",
            f"Ollama holds the model with a {context:,}-token context window: a full prompt "
            "doesn't fit, and Ollama cuts its front (the grounding rules) without saying so. "
            "Set OLLAMA_NUM_CTX=16384, which prompts are then fitted to.",
        )
    return None


def _capped_finding(context: int, asked: int) -> Finding | None:
    """A window smaller than the OLLAMA_NUM_CTX asked for."""

    if context >= asked:
        return None
    return Finding(
        "warning",
        "OLLAMA_NUM_CTX",
        f"Ollama holds the model with a {context:,}-token context window, not the "
        f"{asked:,} of OLLAMA_NUM_CTX. If that is the most this model reads, set "
        f"OLLAMA_NUM_CTX={context} so that every prompt is fitted to it. If another "
        "program loaded it that way, Ollama loads it again each time they take turns.",
    )


def _device(path: Path) -> int | None:
    for candidate in (path, *path.parents):
        try:
            return candidate.stat().st_dev
        except OSError:
            continue
    return None


def diagnose(
    settings: AppSettings,
    *,
    chunk_counts: dict[str, int] | None = None,
    memory_limit: Callable[[], int | None] = _memory_limit,
    disk_usage: Callable[[str], Any] = shutil.disk_usage,
    environ: dict[str, str] | None = None,
    cpu_count: int | None = None,
    ollama_models: Callable[[AppSettings], list[str] | None] | None = None,
    ollama_loaded: Callable[[AppSettings], tuple[int, int] | None] | None = None,
    index: IndexSize | None = None,
    ocr_installed: Callable[[], bool] | None = None,
    check_bucket: Callable[[AppSettings], str | None] | None = None,
    check_mailbox: Callable[[AppSettings], str | None] | None = None,
    lost: Mapping[str, int] | None = None,
) -> list[Finding]:
    """Every finding for ``settings`` on this machine; ``chunk_counts`` (document ->
    passages) adds the index's, ``lost`` (workspace -> originals) the lost ones'."""

    env = os.environ if environ is None else environ
    found: list[Finding] = []

    # Uploads are received into the temp directory before any route runs, and
    # background imports and migration bundles are copied there again without
    # IMPORT_SPOOL_DIR: a temp directory smaller than what MAX_IMPORT_BYTES or
    # MAX_MIGRATE_BYTES lets in (in Docker, a memory-backed /tmp) refuses them (507).
    temp = tempfile.gettempdir()
    # Documents are parsed in a forkserver child (PARSE_TIMEOUT_SECONDS), which listens
    # on a Unix socket under the temp directory: past the socket path limit (104 bytes on
    # macOS, 108 on Linux) every upload failed with "AF_UNIX path too long" (measured with
    # a 120-character TMPDIR).
    if float(settings.parse_timeout_seconds) > 0 and len(temp) > _TEMP_PATH_MAX:
        found.append(
            Finding(
                "warning",
                "TMPDIR",
                f"The temp directory's path is {len(temp)} characters ({temp}); document "
                "parsing opens a Unix socket under it, and paths that long fail "
                '("AF_UNIX path too long"), so every upload would fail. Point TMPDIR at a '
                "shorter path (e.g. /tmp).",
            )
        )
    try:
        temp_free = int(disk_usage(temp).free)
    except (OSError, AttributeError, TypeError, ValueError):
        temp_free = None
    biggest = max(int(settings.max_import_bytes), int(settings.max_migrate_bytes))
    needed = biggest if settings.import_spool_dir else biggest * 2
    if temp_free is not None and temp_free < needed:
        found.append(
            Finding(
                "note",
                "TMPDIR",
                f"{temp_free // 1024**2} MB are free in {temp}, where uploads are received; "
                f"an import or migration bundle up to {biggest // 1024**2} MB is allowed"
                + ("" if settings.import_spool_dir else ", and needs room for two copies")
                + ". A bigger one is refused (507): point TMPDIR at the data volume, or "
                "raise API_TMP_SIZE and API_MEM_LIMIT, and set IMPORT_SPOOL_DIR "
                "(docker-compose.yml puts both on the data volume).",
            )
        )

    found += [Finding("note", each.setting, each.message) for each in unused_settings(settings)]
    if settings.backup_dir and not settings.raw_document_dir:
        found.append(
            Finding(
                "warning",
                "BACKUP_DIR",
                "Backups are written but hold no documents: originals are kept only with "
                "RAW_DOCUMENT_DIR, so a restore would have nothing to index.",
            )
        )
    if settings.backup_dir and settings.raw_document_dir:
        backup_device = _device(Path(settings.backup_dir))
        data_device = _device(Path(settings.raw_document_dir))
        if backup_device is not None and backup_device == data_device:
            found.append(
                Finding(
                    "note",
                    "BACKUP_DIR",
                    "Backups are on the same disk (or volume) as the originals they back "
                    "up: a lost disk loses both. Copy them elsewhere too.",
                )
            )

    if settings.backup_dir and not settings.backup_deleted_keep_days:
        aside = _deleted_backups(Path(settings.backup_dir))
        if aside:
            found.append(
                Finding(
                    "note",
                    "BACKUP_DELETED_KEEP_DAYS",
                    f"{aside} deleted workspace(s) still have backups in "
                    f"{Path(settings.backup_dir) / '.deleted'}: their documents are on disk "
                    "until removed. Set BACKUP_DELETED_KEEP_DAYS to remove them in time.",
                )
            )

    for setting, directory in enabled_store_directories(settings):
        try:
            usage = disk_usage(str(directory))
        except OSError:
            continue
        if usage.free < _LOW_DISK_BYTES or usage.free < usage.total * _LOW_DISK_SHARE:
            found.append(
                Finding(
                    "warning",
                    setting,
                    f"Only {usage.free // 1024**2} MB free where {setting} writes "
                    f"({directory}): uploads, backups and the job store fail when it fills.",
                )
            )

    limit = memory_limit()
    if limit:
        models = (
            _MODELS_BYTES_FP32 if not settings.reranker_onnx_file.strip() else _MODELS_BYTES_INT8
        )
        # The backlog is held as uploaded; only the documents being indexed at once
        # (INGEST_WORKERS of them, each at most MAX_UPLOAD_BYTES) are held parsed.
        pending = int(settings.ingest_max_pending_bytes)
        parsing = int(settings.ingest_workers) * min(int(settings.max_upload_bytes), pending)
        ingest = pending + parsing * (_INGEST_EXPANSION - 1)
        needed = models + ingest
        if needed > limit * 0.9:
            found.append(
                Finding(
                    "warning",
                    "INGEST_MAX_PENDING_BYTES",
                    f"The models (~{models // 1024**2} MB) and a full ingest backlog "
                    f"(~{ingest // 1024**2} MB with {settings.ingest_workers} documents "
                    f"being parsed) can need ~{needed // 1024**2} MB, "
                    f"against {limit // 1024**2} MB available: the process may be killed "
                    "for memory. Lower INGEST_MAX_PENDING_BYTES or raise the limit.",
                )
            )
    if not int(settings.parse_memory_limit_mb):
        found.append(
            Finding(
                "note",
                "PARSE_MEMORY_LIMIT_MB",
                "Parsing has no memory cap (0): a pathological file can take the server's "
                "memory with it. On Linux, set PARSE_MEMORY_LIMIT_MB (e.g. "
                f"{OCR_PARSE_MEMORY_MB}, which OCR needs).",
            )
        )
    elif (
        int(settings.parse_memory_limit_mb) < OCR_PARSE_MEMORY_MB
        and float(settings.parse_timeout_seconds) > 0
        and (ocr_installed() if ocr_installed is not None else ocr_available())
    ):
        found.append(
            Finding(
                "warning",
                "PARSE_MEMORY_LIMIT_MB",
                f"{settings.parse_memory_limit_mb} MB is less than OCR needs "
                f"(~{OCR_PARSE_MEMORY_MB} MB of address space): scanned pages and pictures "
                f"fail to parse. Raise it to {OCR_PARSE_MEMORY_MB}, or 0 for no cap.",
            )
        )

    found.extend(_key_file_findings(settings))
    if settings.spreadsheet_calculations and not settings.raw_document_dir:
        found.append(
            Finding(
                "warning",
                "SPREADSHEET_CALCULATIONS",
                "Nothing is calculated: it reads the stored originals, which aren't kept "
                "(set RAW_DOCUMENT_DIR).",
            )
        )
    if settings.chat_history_enabled and not (
        settings.api_keys_file or settings.trusted_header_user
    ):
        found.append(
            Finding(
                "warning",
                "CHAT_HISTORY_ENABLED",
                "Everyone who uses this server sees the same chat history: it has no named "
                "keys (API_KEYS_FILE) and no sign-in (TRUSTED_HEADER_USER) to tell people "
                "apart.",
            )
        )
    if not settings.auth_required:
        found.append(
            Finding(
                "note",
                "API_KEY",
                "No API key: anyone who can reach the port can read, upload and delete. "
                "Fine on 127.0.0.1; set API_KEY before exposing it.",
            )
        )
    elif not int(settings.failed_key_attempts_per_minute) and not int(
        settings.rate_limit_per_minute
    ):
        found.append(
            Finding(
                "note",
                "FAILED_KEY_ATTEMPTS_PER_MINUTE",
                "With a key and no limit on wrong ones (0), a key can be guessed at full speed.",
            )
        )

    found.extend(_exposure_findings(settings, env))

    workers = env.get("WEB_CONCURRENCY", "").strip()
    if workers.isdigit() and int(workers) > 1:
        found.append(
            Finding(
                "warning",
                "WEB_CONCURRENCY",
                f"{workers} server processes: the caches, locks, question slots and job "
                "queue are per process, so they wouldn't see each other's work. Run one.",
            )
        )
    # UV_EXTRAS is a build argument: compose passes it to the container too (env_file),
    # so a pulled release — built without the extra — runs with it set and no OCR, and
    # scanned PDFs and pictures failed with nothing saying why.
    if "ocr" in env.get("UV_EXTRAS", "").split():
        installed = ocr_installed() if ocr_installed is not None else ocr_available()
        if not installed:
            found.append(
                Finding(
                    "warning",
                    "UV_EXTRAS",
                    "UV_EXTRAS asks for OCR but this server has none (a pulled image is "
                    "built without it), so scanned PDFs and pictures can't be read: "
                    f"{ocr_install_hint()}.",
                )
            )
    cpus = cpu_count if cpu_count is not None else (os.cpu_count() or 1)
    if int(settings.ingest_workers) > cpus:
        found.append(
            Finding(
                "note",
                "INGEST_WORKERS",
                f"{settings.ingest_workers} ingest workers on {cpus} CPUs: they wait on "
                "each other, and each holds a document in memory.",
            )
        )

    if settings.llm_provider == "ollama":
        pulled = (ollama_models or _ollama_models)(settings)
        wanted = settings.llm_model.strip()
        if pulled is not None and wanted and not is_pulled(wanted, pulled):
            found.append(
                Finding(
                    "warning",
                    "LLM_MODEL",
                    f"Ollama is reachable but has no model '{wanted}': every question "
                    f"will fail until it is pulled (`ollama pull {wanted}`) or LLM_MODEL "
                    "names one it has"
                    + (f" ({', '.join(sorted(pulled)[:5])})." if pulled else "."),
                )
            )
        loaded = (ollama_loaded or _ollama_loaded)(settings)
        if loaded is not None:
            asked = int(settings.ollama_num_ctx)
            window = _capped_finding(loaded[0], asked) if asked else _context_finding(*loaded)
            if window is not None:
                found.append(window)

    if settings.s3_bucket.strip():
        problem = (check_bucket or _check_bucket)(settings)
        if problem is not None:
            found.append(
                Finding(
                    "warning",
                    "S3_BUCKET",
                    f"The bucket {settings.s3_bucket.strip()} can't be listed: {problem}. "
                    "Nothing in it is indexed until it can (GET /watch says the same).",
                )
            )

    if settings.imap_host.strip():
        problem = (check_mailbox or _check_mailbox)(settings)
        if problem is not None:
            found.append(
                Finding(
                    "warning",
                    "IMAP_HOST",
                    f"The mailbox can't be read: {problem}. No mail is indexed until it can "
                    "(GET /watch says the same).",
                )
            )
        found.extend(_mail_readers_findings(settings))

    for label, originals in (lost or {}).items():
        named = "" if label == "default" else f" {label}"
        found.append(
            Finding(
                "warning",
                "Index",
                f"Workspace '{label}' has {originals} stored originals and no indexed "
                f"document: its index looks lost. `docrag rebuild{named}` or POST "
                "/admin/rebuild indexes them again.",
            )
        )

    if index is not None:
        found.extend(_index_findings(index, memory_limit()))

    for name, count in sorted((chunk_counts or {}).items()):
        if count > LARGE_DOCUMENT_CHUNKS:
            found.append(
                Finding(
                    "note",
                    name,
                    f"{count} passages: a re-index ties up an ingest worker for a long time, "
                    "and a summary reads a sample of it. Splitting it may serve better.",
                )
            )
    return found


# A share of the machine's memory the vectors alone take that is worth saying.
_VECTOR_MEMORY_SHARE = 0.25


def _index_findings(index: IndexSize, memory: int | None) -> list[Finding]:
    found: list[Finding] = []
    megabytes = index.vector_bytes // (1024 * 1024)
    if index.status == "red":
        found.append(
            Finding(
                "warning",
                "QDRANT",
                "Qdrant reports the collection as red: an operation on it failed (a full "
                "disk is the usual cause). Its log says which; searches may miss passages "
                "until it recovers.",
            )
        )
    if memory and index.vector_bytes > memory * _VECTOR_MEMORY_SHARE:
        found.append(
            Finding(
                "warning",
                "QDRANT",
                f"{index.points} passages: their vectors alone take about {megabytes} MB, "
                f"over a quarter of this machine's {memory // (1024 * 1024)} MB. Qdrant "
                "needs that much memory or reads them from disk on every search; "
                "QDRANT_QUANTIZATION=scalar searches a copy a quarter the size.",
            )
        )
    else:
        found.append(
            Finding(
                "note",
                "QDRANT",
                f"{index.points} passages in {index.segments} segment(s), status "
                f"{index.status}; their vectors take about {megabytes} MB (an estimate "
                "from the count: Qdrant reports no sizes per collection).",
            )
        )
    return found


# A shared key shorter than this can be worked through (new keys are 47 characters).
_SHORT_KEY_CHARS = 16
# Keys that expire within this long are named.
_EXPIRY_WARNING_SECONDS = 14 * 86400


def _is_local_host(host: str) -> bool:
    """This machine, or a name only a private network resolves (a compose service)."""

    if "." not in host and ":" not in host:
        return True
    if host in ("host.docker.internal", "::1"):
        return True
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


def _bare_host(name: str) -> str:
    """An ALLOWED_HOSTS entry without its port or brackets, lowercased."""

    name = name.strip().lower()
    if name.startswith("["):
        return name[1 : name.find("]")] if "]" in name else name[1:]
    return name.rsplit(":", 1)[0] if name.count(":") == 1 else name


# Names no public DNS answers for (RFC 2606/6761, and mDNS): not a proxied site.
_PRIVATE_SUFFIXES = (".test", ".local", ".localhost", ".internal", ".lan", ".home.arpa")


def _is_public_name(host: str) -> bool:
    """A host name the public reaches a server by (so a proxy is likely in front)."""

    host = host.rstrip(".")
    if host in ("", "*") or _is_local_host(host) or host.endswith(_PRIVATE_SUFFIXES):
        return False
    try:
        return ipaddress.ip_address(host).is_global
    except ValueError:
        return True


def _exposure_findings(settings: AppSettings, env: Mapping[str, str]) -> list[Finding]:
    """Settings that quietly open the server up."""

    found: list[Finding] = []
    if "*" in [part.strip() for part in env.get("FORWARDED_ALLOW_IPS", "").split(",")]:
        found.append(
            Finding(
                "warning",
                "FORWARDED_ALLOW_IPS",
                "'*' believes the client address any caller claims (X-Forwarded-For): the "
                "rate limits and the audit log's addresses can be faked. Name your proxy.",
            )
        )
    elif not env.get("FORWARDED_ALLOW_IPS", "").strip() and any(
        _is_public_name(_bare_host(name)) for name in settings.allowed_hosts
    ):
        found.append(
            Finding(
                "warning",
                "FORWARDED_ALLOW_IPS",
                "ALLOWED_HOSTS names a public host, so a reverse proxy is likely, but "
                "FORWARDED_ALLOW_IPS is unset: every client then shares the proxy's address, "
                "so one client's wrong keys lock everyone out. Name your proxy.",
            )
        )
    shared = (settings.api_key, settings.api_read_key, settings.metrics_key)
    if any(0 < len(key.get_secret_value()) < _SHORT_KEY_CHARS for key in shared):
        found.append(
            Finding(
                "warning",
                "API_KEY_LENGTH",
                f"API_KEY, API_READ_KEY or METRICS_KEY is shorter than {_SHORT_KEY_CHARS} "
                "characters: "
                "short enough to guess. `docrag new-key` prints a long random one.",
            )
        )
    if settings.url_ingest_enabled and settings.url_ingest_allow_private:
        found.append(
            Finding(
                "warning",
                "URL_INGEST_ALLOW_PRIVATE",
                "Anyone who may add a document by URL can make the server fetch addresses "
                "on its own network (cloud metadata services included) and read them.",
            )
        )
    if settings.auth_required and "*" in settings.cors_allow_origins:
        found.append(
            Finding(
                "warning",
                "CORS_ALLOW_ORIGINS",
                "'*' lets any web page call this API from a visitor's browser with a key "
                "it was given. Name the origins that need it.",
            )
        )
    host = urlsplit(settings.qdrant_url).hostname or ""
    if not settings.qdrant_api_key and host and not _is_local_host(host):
        found.append(
            Finding(
                "warning",
                "QDRANT_API_KEY",
                f"Qdrant at {host} is used without a key: anyone who can reach it reads "
                "or drops the index, whatever DocRAG's own keys say.",
            )
        )
    return found


def _mail_readers_findings(settings: AppSettings) -> list[Finding]:
    """A mailbox indexed where everyone who may use the server reads it."""

    from api.keys import key_ring

    workspace = settings.imap_workspace.strip()
    where = f"the '{workspace}' workspace" if workspace else "the default workspace"
    if not settings.auth_required and not settings.trusted_header_user.strip():
        who = "no key is asked for, so anyone who reaches this server can read it"
    else:
        ring = key_ring(settings.api_keys_file) if settings.api_keys_file else None
        people = [g for g in ((ring.users if ring else None) or {}).values() if g is not None]
        grants = [*(grant for _, grant in ring.entries), *people] if ring else []
        # Signed in by the proxy with nobody listed: each of them may use every workspace.
        anyone_signed_in = settings.trusted_header_user.strip() and not people
        if not anyone_signed_in and any(not grant.can_use(workspace) for grant in grants):
            return []
        who = "everyone with a key or a sign-in can read it"
    return [
        Finding(
            "warning",
            "IMAP_WORKSPACE",
            f"The mail is indexed into {where}, and {who}. Give it a workspace of its own "
            "(IMAP_WORKSPACE) and limit who may use it in API_KEYS_FILE.",
        )
    ]


def _key_use_findings(entries: Sequence[tuple[bytes, KeyGrant]]) -> list[Finding]:
    """Named keys that have expired or are about to, and when each was last used."""

    from api.keys import last_used

    grants = {grant.name: grant for _, grant in entries}
    now = time.time()
    found: list[Finding] = []

    def names(wanted: Callable[[KeyGrant], bool]) -> str:
        return ", ".join(sorted(g.name for g in grants.values() if wanted(g))[:10])

    if expired := names(lambda g: g.expired):
        found.append(Finding("note", "API_KEYS_FILE", f"Key(s) expired, so refused: {expired}."))
    if soon := names(
        lambda g: (
            not g.expired
            and g.expires_at is not None
            and g.expires_at - now < _EXPIRY_WARNING_SECONDS
        )
    ):
        found.append(
            Finding("note", "API_KEYS_FILE", f"Key(s) that expires within 14 days: {soon}.")
        )
    # Only a running server has seen any use.
    used = last_used()
    if used:
        seen = ", ".join(
            f"{name} last used {int((now - when) // 60)} min ago"
            for name, when in sorted(used.items())[:20]
            if name in grants
        )
        unused = names(lambda g: g.name not in used and not g.expired)
        text = "; ".join(
            part
            for part in (seen, f"not used since this server started: {unused}" if unused else "")
            if part
        )
        if text:
            found.append(Finding("note", "API_KEYS_FILE", f"{text}."))
    return found


def _key_file_findings(settings: AppSettings) -> list[Finding]:
    """API_KEYS_FILE that doesn't read (no key from it works), that others can read,
    or that names workspaces this server doesn't have."""

    path = settings.api_keys_file
    if not path:
        return []
    from api.keys import key_file_error, key_ring, shared_key_hashes

    shared = shared_key_hashes(
        settings.api_key.get_secret_value(), settings.api_read_key.get_secret_value()
    )
    error = key_file_error(path, shared)
    if error is not None:
        return [Finding("warning", "API_KEYS_FILE", f"{error} No key from it is accepted.")]
    found: list[Finding] = []
    try:
        mode = os.stat(path).st_mode
    except OSError:
        mode = 0
    if mode & 0o004:
        found.append(
            Finding(
                "note",
                "API_KEYS_FILE",
                "Anyone on this machine can read the keys file (it holds hashes, not "
                "keys, but says who may use what): chmod 600 it.",
            )
        )
    ring = key_ring(path, shared)
    found.extend(_key_use_findings(ring.entries))
    people = [grant for grant in (ring.users or {}).values() if grant is not None]
    if ring.users and not settings.trusted_header_user:
        found.append(
            Finding(
                "warning",
                "API_KEYS_FILE",
                "Its [[user]] tables do nothing: people are signed in by a proxy, which "
                "needs TRUSTED_HEADER_USER.",
            )
        )
    if not settings.workspaces_enabled:
        limited = [
            grant.name
            for grant in [*(grant for _, grant in ring.entries), *people]
            if grant.workspaces is not None and grant.workspaces != frozenset({"default"})
        ]
        if limited:
            found.append(
                Finding(
                    "note",
                    "API_KEYS_FILE",
                    "Limited to named workspaces while WORKSPACES_ENABLED is off: "
                    + ", ".join(limited[:10]),
                )
            )
    return found


def _deleted_backups(backup_dir: Path) -> int:
    """How many deleted workspaces' backups are set aside under ``backup_dir``."""

    try:
        return sum(1 for path in (backup_dir / ".deleted").iterdir() if path.is_dir())
    except OSError:
        return 0
