"""ASGI middleware that rejects unauthorized or oversized requests before their body.

FastAPI reads (and for multipart, spools to disk) a request's whole body *before* it
runs route dependencies — ``require_api_key`` included. So with ``API_KEY`` set, an
unauthenticated client could still stream gigabytes at ``POST /documents`` and fill the
temp disk before being told 401, and ``read_upload_within_limit`` bounded memory only
after the spool had already happened. This checks the key and the size from the
headers alone, and counts bytes for a body sent without a ``Content-Length``.

``require_api_key`` stays on every guarded route as defence in depth; both share
``api_key_matches`` so the two can't disagree.
"""

from __future__ import annotations

import functools
import ipaddress
import json
import logging
import re
import tempfile
import time
from collections.abc import Callable, Mapping
from typing import Any
from urllib.parse import urlsplit

from starlette.types import ASGIApp, Message, Receive, Scope, Send

from api.audit import set_actor
from api.dependencies import (
    NOT_LISTED_ERROR,
    READ_ONLY_KEY_ERROR,
    _same_key,
    get_app_settings,
    key_grant,
    metrics_key_matches,
    person_grant,
    remember_grant,
)
from api.keys import RESERVED_NAMES, KeyGrant, note_used
from api.metrics import auth_failures_total, rate_limited_total
from api.rate_limit import RateLimiter, client_bucket, retry_after_seconds
from api.settings import AppSettings
from api.storage import receiving_room

logger = logging.getLogger(__name__)

# Every route under these prefixes (and the exact paths) is key-guarded; see CLAUDE.md.
# /health, /health/ready, /config and the static frontend stay open. The API docs are
# guarded too: open, they listed every route and schema of a key-protected instance.
GUARDED_PREFIXES = (
    "/documents",
    "/questions",
    "/traces",
    "/feedback",
    "/workspaces",
    "/watch",
    "/query-log",
    "/backups",
    "/admin",
    "/shares",
    "/chats",
    "/schedules",
    "/extractions",
    "/registers",
    "/v1",
    "/docs",
    "/redoc",
)
GUARDED_EXACT = frozenset(
    {"/metrics", "/export", "/access", "/search", "/import", "/openapi.json", "/answer-cache"}
)
# Room for the multipart boundary and part headers around an upload's own bytes.
UPLOAD_OVERHEAD_BYTES = 64 * 1024
# JSON bodies (a question with its history, feedback) are a few tens of KB at most.
MAX_JSON_BODY_BYTES = 1024 * 1024
# What RATE_LIMIT_PER_MINUTE counts: requests that change something. Reads (the corpus
# listing, an upload's progress polled every second) never are.
RATE_LIMITED_METHODS = frozenset({"POST", "PUT", "PATCH", "DELETE"})
# Where the guard leaves a rate-limited request's charge for more (``charge_rate_limit``).
RATE_CHARGE_KEY = "docrag.rate_charge"


def charge_rate_limit(scope: Scope, cost: float) -> float:
    """Charge ``cost`` more tokens to the bucket the guard charged this request to: 0.0
    when allowed (or nothing is limited), else seconds to wait."""

    charge = scope.get(RATE_CHARGE_KEY)
    if charge is None or cost <= 0:
        return 0.0
    return float(charge(cost=cost))


def route_path(scope: Scope) -> str:
    """The path the routes match on: without the ``root_path`` prefix.

    Behind ``uvicorn --root-path /prefix`` a request's ``path`` is ``/prefix/documents``
    while the router (Starlette strips ``root_path``) still serves it as ``/documents``,
    so matching on the raw path let every guarded route through unchecked.
    """

    path: str = scope.get("path", "")
    root: str = scope.get("root_path", "")
    if root and (path == root or path.startswith(root + "/")):
        return path[len(root) :] or "/"
    return path


def is_rate_limited(method: str, path: str) -> bool:
    """Requests RATE_LIMIT_PER_MINUTE counts: changes, plus the export, which reads
    every stored original. Not a chat saved to the history: it follows a question that
    was counted, and counting both halved what a person may ask. Nor stopping an answer."""

    if path.startswith(("/chats/", "/questions/streams/")):
        return False
    return method in RATE_LIMITED_METHODS or (
        method == "GET"
        and (
            path in ("/export", "/traces/export", "/admin/migrate/export")
            # A stored original: a whole file, as sent; or a version's text, parsed from
            # one (and holding one of the two parse slots while it is).
            or (path.startswith("/documents/") and path.endswith("/original"))
            or (path.startswith("/documents/") and "/versions/" in path and path.endswith("/text"))
            # A background export's bundle, the whole server in one download.
            or path.startswith("/admin/migrate/export/")
            # A stored backup's download reads a whole archive, like /export.
            or (path.startswith("/backups/") and path.count("/") == 2)
        )
    )


def is_guarded_path(path: str) -> bool:
    if path in GUARDED_EXACT:
        return True
    return any(path == prefix or path.startswith(prefix + "/") for prefix in GUARDED_PREFIXES)


_REINDEX_OR_TAGS = re.compile(
    r"^/documents/.+/(?:reindex|rename|tags|refresh|refresh-settings|versions/[^/]+/restore)$"
)

_JOB_RETRY = re.compile(r"^/documents/jobs/[^/]+/retry$")


def needs_full_key(method: str, path: str) -> bool:
    """Routes the read-only key (API_READ_KEY) may not use: changes to the corpus, and
    operator data (feedback, metrics, the full export)."""

    if path in ("/metrics", "/export", "/query-log", "/traces/export", "/answer-cache") or (
        path == "/feedback" and method == "GET"
    ):
        return True
    # Stored backups and the consistency report: operator data, whatever the method.
    if path.startswith(("/backups", "/admin/")):
        return True
    if method == "POST" and path in ("/import", "/watch/scan", "/query-log/recheck"):
        return True
    if method in ("POST", "PUT", "DELETE") and (
        path == "/workspaces" or path.startswith("/workspaces/")
    ):
        return True
    # What the server asks on its own, and is billed for.
    if method in ("POST", "DELETE") and (path == "/schedules" or path.startswith("/schedules/")):
        return True
    if method in ("POST", "PATCH", "DELETE") and (
        path == "/registers" or path.startswith("/registers/")
    ):
        return True
    if method == "DELETE" and path.startswith("/documents/"):
        return True
    if method == "POST" and path in (
        "/documents",
        "/documents/reindex",
        "/documents/from-url",
        "/documents/from-sitemap",
        "/documents/archive",
        "/documents/archive-from-url",
        "/documents/preview",
    ):
        return True
    if method == "POST" and _JOB_RETRY.match(path) is not None:
        return True
    return method in ("POST", "PATCH") and _REINDEX_OR_TAGS.match(path) is not None


def body_limit(method: str, path: str, settings: AppSettings) -> int:
    if method == "POST" and path in ("/documents", "/documents/preview"):
        return int(settings.max_upload_bytes) + UPLOAD_OVERHEAD_BYTES
    # A zip of documents is budgeted as a backup is (each member is still capped at
    # MAX_UPLOAD_BYTES by the route).
    if method == "POST" and path in ("/import", "/backups/verify", "/documents/archive"):
        return int(settings.max_import_bytes) + UPLOAD_OVERHEAD_BYTES
    if method == "POST" and path == "/admin/migrate/import":
        return int(settings.max_migrate_bytes) + UPLOAD_OVERHEAD_BYTES
    # A shared conversation carries its passages' text: more than a question's JSON.
    if method == "POST" and path == "/shares":
        return int(settings.share_max_bytes)
    if method == "PUT" and path.startswith("/chats/"):
        return int(settings.chat_history_max_bytes)
    return MAX_JSON_BODY_BYTES


class _BodyTooLarge(Exception):
    pass


_LOOPBACK_NAMES = frozenset({"localhost", "localhost.localdomain"})


def _host_name(netloc: str) -> str:
    """``netloc``'s host, lowercased, without its port or a trailing dot ("[::1]:8000"
    gives "::1")."""

    netloc = netloc.strip().lower()
    if netloc.startswith("["):
        end = netloc.find("]")
        return netloc[1:end] if end > 0 else netloc
    if netloc.count(":") == 1:
        netloc = netloc.split(":", 1)[0]
    return netloc.rstrip(".")


def _is_ip(host: str) -> bool:
    try:
        ipaddress.ip_address(host)
    except ValueError:
        return False
    return True


def _known_host(host: str, settings: AppSettings) -> bool:
    """Whether a request may name ``host``: an IP address (DNS rebinding needs a name
    the attacker controls), localhost, an ALLOWED_HOSTS name or a CORS origin's host."""

    if not host or _is_ip(host) or host in _LOOPBACK_NAMES or host.endswith(".localhost"):
        return True
    allowed = {_host_name(name) for name in settings.allowed_hosts}
    if "*" in allowed or host in allowed:
        return True
    return host in {_host_name(urlsplit(origin).netloc) for origin in settings.cors_allow_origins}


# Reads that write a bundle or hand over everything: refused from another site even as
# a top-level page load (a link can't be a reason to start one).
_EXPORT_EXACT = frozenset({"/export", "/traces/export"})
_EXPORT_PREFIXES = ("/admin/migrate/export", "/backups/")


def _is_export(path: str) -> bool:
    return path in _EXPORT_EXACT or path.startswith(_EXPORT_PREFIXES)


def cross_site_refusal(
    method: str, headers: dict[bytes, bytes], settings: AppSettings, path: str = ""
) -> tuple[int, str] | None:
    """Why a browser-made request from another site is refused (status, detail), or
    None. A ``Host`` this server isn't known by is DNS rebinding (an attacker's name
    pointed at this address, read as same-origin); a change whose ``Origin`` is another
    site's, or that the browser marks cross-site, is a page posting here. Requests with
    neither header (the CLI, MCP, curl) pass."""

    host_header = headers.get(b"host", b"").decode("latin-1")
    host = _host_name(host_header)
    if not _known_host(host, settings):
        return (
            400,
            f"This server isn't known by the name {host!r}. If that is its address, add it "
            'to ALLOWED_HOSTS (e.g. ALLOWED_HOSTS=["' + host + '"]).',
        )
    if method not in RATE_LIMITED_METHODS:
        return _cross_site_read(path, headers, settings)
    detail = (
        "Refused a change sent from another site. If this page is yours, add its origin "
        "to CORS_ALLOW_ORIGINS or its host to ALLOWED_HOSTS."
    )
    if headers.get(b"sec-fetch-site", b"").lower() == b"cross-site":
        return 403, detail
    origin = headers.get(b"origin")
    if origin is None:
        return None
    text = origin.decode("latin-1").strip()
    if text.lower() == "null":
        return 403, detail
    if text in settings.cors_allow_origins:
        return None
    netloc = urlsplit(text).netloc.lower()
    if netloc and netloc == host_header.strip().lower():
        return None
    # A named host only: ALLOWED_HOSTS=["*"] lets any Host through, never any Origin.
    if _origin_is_allowed_host(text, settings):
        return None
    return 403, detail


_DEFAULT_PORTS = {"http": 80, "https": 443}


def _origin_is_allowed_host(origin: str, settings: AppSettings) -> bool:
    """``origin`` is an ALLOWED_HOSTS host on that entry's port: the one it names, else
    its scheme's default. Another port of the same host is another site's page (a dev
    server, a notebook) and is not let through by the host name alone."""

    parts = urlsplit(origin)
    if parts.scheme not in _DEFAULT_PORTS or not parts.hostname:
        return False
    try:
        port = parts.port or _DEFAULT_PORTS[parts.scheme]
    except ValueError:
        return False
    host = parts.hostname.rstrip(".")
    for name in settings.allowed_hosts:
        if _host_name(name) != host:
            continue
        named = urlsplit(f"//{name.strip()}")
        try:
            wanted = named.port
        except ValueError:
            continue
        if port == (wanted or _DEFAULT_PORTS[parts.scheme]):
            return True
    return False


def _cross_site_read(
    path: str, headers: dict[bytes, bytes], settings: AppSettings
) -> tuple[int, str] | None:
    """A read the browser marks cross-site that isn't someone following a link (an
    ``<img>``, a ``fetch``, an iframe): another site making this server work, e.g.
    ``<img src=".../admin/migrate/export">`` writing a bundle on every page view. An
    export is refused from another site even as a page load, and from a same-site page
    (another port, a sibling subdomain) unless followed as a link. A CORS_ALLOW_ORIGINS
    origin's fetch passes."""

    site = headers.get(b"sec-fetch-site", b"").lower()
    navigating = headers.get(b"sec-fetch-mode", b"").lower() == b"navigate"
    if site == b"same-site":
        # Another port of this host, or a sibling subdomain: its pages may not make
        # this server write an export bundle either. Other reads stay open to them.
        if navigating or not _is_export(path):
            return None
    elif site != b"cross-site":
        return None
    origin = headers.get(b"origin")
    if origin is not None and origin.decode("latin-1").strip() in settings.cors_allow_origins:
        return None
    if navigating and not _is_export(path):
        return None
    return (
        403,
        "Refused a request made by another site. Open this address directly, or add the "
        "page's origin to CORS_ALLOW_ORIGINS.",
    )


# At most one "refused for its key" log line in this long.
AUTH_WARNING_INTERVAL_SECONDS = 60.0


def _address(scope: Scope) -> str:
    client = scope.get("client")
    return client_bucket(str(client[0])) if client else "unknown"


def _guess_bucket(scope: Scope) -> str:
    # Wrong-key guesses count by /48 for IPv6: one site's allocation.
    client = scope.get("client")
    return client_bucket(str(client[0]), 48) if client else "unknown"


# Sent by the reverse proxy with TRUSTED_HEADER_USER: TRUSTED_HEADER_SECRET.
PROXY_SECRET_HEADER = b"x-docrag-proxy-secret"
# A user name longer than this, or with control characters, isn't one a proxy sends.
_USER_NAME_RE = re.compile(r"[^\x00-\x1f\x7f]{1,200}")


def _user_header(settings: AppSettings) -> bytes:
    return settings.trusted_header_user.strip().lower().encode("ascii")


def proxy_vouched(settings: AppSettings, headers: Mapping[bytes, bytes]) -> bool:
    """Whether the request carries TRUSTED_HEADER_SECRET: it came through the proxy
    (compared as digests, as keys are, so timing says nothing of the secret's length)."""

    if not _user_header(settings):
        return False
    supplied = headers.get(PROXY_SECRET_HEADER, b"")
    return _same_key(supplied, settings.trusted_header_secret.get_secret_value())


def repeated_sign_in_header(settings: AppSettings, raw_headers: list[tuple[bytes, bytes]]) -> bool:
    """A sign-in header sent twice (a proxy that adds rather than replaces): which copy
    counts would depend on their order, so the request is refused, as a repeated
    X-API-Key is."""

    name = _user_header(settings)
    if not name:
        return False
    names = [key.lower() for key, _ in raw_headers]
    return names.count(name) > 1 or names.count(PROXY_SECRET_HEADER) > 1


def _read_bearer_key(scope: Scope, settings: AppSettings) -> str | None:
    """On ``/v1``, a key sent as ``Authorization: Bearer`` (all an OpenAI client can send)
    becomes the request's X-API-Key, so everything after this judges it as one. An
    X-API-Key sent as well is the one that counts, as is a user the proxy signed in: such
    a client always sends some bearer key. Returns why the request is refused, or None."""

    raw = scope.get("headers", [])
    sent = [value for name, value in raw if name.lower() == b"authorization"]
    if len(sent) > 1:
        return "Send a single Authorization header."
    headers = {name.lower(): value for name, value in raw}
    if not sent or b"x-api-key" in headers or signed_in_user(settings, headers) is not None:
        return None
    scheme, _, key = sent[0].strip().partition(b" ")
    if scheme.lower() == b"bearer" and key.strip():
        scope["headers"] = [*raw, (b"x-api-key", key.strip())]
    return None


def signed_in_user(settings: AppSettings, headers: Mapping[bytes, bytes]) -> str | None:
    """The user TRUSTED_HEADER_USER names, when the proxy's secret came with it and no
    X-API-Key did (a key is judged as a key); None otherwise: without the secret the
    header is anyone's to send."""

    name = _user_header(settings)
    if not name or b"x-api-key" in headers or not proxy_vouched(settings, headers):
        return None
    user = headers.get(name, b"").decode("utf-8", "replace").strip()
    return user if user and _USER_NAME_RE.fullmatch(user) else None


class RequestGuardMiddleware:
    def __init__(self, app: ASGIApp) -> None:
        self.app = app
        # One limiter per configured rate, so a settings override (tests) gets its own.
        self._limiters: dict[int, RateLimiter] = {}
        self._failed_key_limiters: dict[int, RateLimiter] = {}
        self._warned_at = float("-inf")
        self._unwarned = 0

    def _rate_limited(
        self,
        scope: Scope,
        settings: AppSettings,
        grant: KeyGrant | None = None,
        cost: float = 1.0,
        *,
        extra: bool = False,
    ) -> float:
        """Spend one token: 0.0 when allowed, else seconds to wait. A named key of
        API_KEYS_FILE has a bucket of its own, wherever it comes from (and may have its
        own rate); the shared keys, which many people hold, one per client address."""

        named = grant is not None and grant.name not in RESERVED_NAMES
        per_minute = int(settings.rate_limit_per_minute)
        if grant is not None and grant.rate_per_minute:
            per_minute = grant.rate_per_minute
        if per_minute <= 0:
            return 0.0
        if extra:
            # More for a request whose own token the guard already took: at most what
            # a full bucket holds past it, or a batch bigger than the limit was refused
            # on every retry.
            cost = min(cost, per_minute - 1)
            if cost <= 0:
                return 0.0
        limiter = self._limiters.setdefault(per_minute, RateLimiter(per_minute))
        client = (
            f"key:{grant.name}"
            if named and grant is not None
            else f"{grant.name}@{_address(scope)}"
            if grant is not None
            else _address(scope)
        )
        wait = limiter.take(client, cost)
        if extra and wait > 0:
            # A retry spends the request's own token first: wait for that one too.
            wait += 60.0 / per_minute
        return wait

    def _refused(self, scope: Scope, reason: str, *, label: str | None = None) -> None:
        """Count a refused request, and say so in the log at most once a minute:
        guessing showed nowhere, and a line per attempt would bury the log. ``label``:
        the metric's reason when ``reason`` says more (the cross-site guard's host)."""

        auth_failures_total.labels(reason=label or reason).inc()
        now = time.monotonic()
        if now - self._warned_at < AUTH_WARNING_INTERVAL_SECONDS:
            self._unwarned += 1
            return
        also = f" ({self._unwarned} more since the last such line)" if self._unwarned else ""
        logger.warning("A request from %s was refused: %s%s.", _address(scope), reason, also)
        self._warned_at, self._unwarned = now, 0

    def _failed_key(self, scope: Scope, settings: AppSettings) -> float:
        """Spend one of this client's wrong-key tokens (FAILED_KEY_ATTEMPTS_PER_MINUTE):
        0.0 when allowed, else seconds to wait."""

        per_minute = int(settings.failed_key_attempts_per_minute)
        if per_minute <= 0:
            return 0.0
        limiter = self._failed_key_limiters.setdefault(per_minute, RateLimiter(per_minute))
        return limiter.take(_guess_bucket(scope))

    def _locked_out(self, scope: Scope, settings: AppSettings) -> float:
        """Seconds until this client may try a key again, spending nothing: 0.0 unless
        its wrong-key tokens are spent. Checked before the key is compared, so a client
        past FAILED_KEY_ATTEMPTS_PER_MINUTE gets no further guesses judged — the right
        key included — until the bucket refills."""

        per_minute = int(settings.failed_key_attempts_per_minute)
        limiter = self._failed_key_limiters.get(per_minute)
        if per_minute <= 0 or limiter is None:
            return 0.0
        return limiter.wait_for(_guess_bucket(scope))

    def _settings(self, scope: Scope) -> AppSettings:
        # Through the app's dependency overrides, so tests (and anything else that
        # overrides get_app_settings) see the same settings the routes do.
        app = scope.get("app")
        overrides: dict[Callable[..., Any], Callable[..., Any]] = getattr(
            app, "dependency_overrides", {}
        )
        provider = overrides.get(get_app_settings, get_app_settings)
        settings: AppSettings = provider()
        return settings

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        path = route_path(scope)
        method = scope.get("method", "")
        if scope["type"] != "http" or method == "OPTIONS" or not is_guarded_path(path):
            await self.app(scope, receive, send)
            return

        settings = self._settings(scope)
        if path.startswith("/v1/"):
            refused = _read_bearer_key(scope, settings)
            if refused is not None:
                await _reject(send, 400, refused)
                return
        raw_headers = scope.get("headers", [])
        headers = {key.lower(): value for key, value in raw_headers}
        if settings.cross_site_guard:
            refusal = cross_site_refusal(method, headers, settings, path)
            if refusal is not None:
                status, detail = refusal
                self._refused(
                    scope,
                    f"cross_site (Host {headers.get(b'host', b'').decode('latin-1')!r}, "
                    f"Origin {headers.get(b'origin', b'').decode('latin-1')!r})",
                    label="cross_site",
                )
                await _reject(send, status, detail)
                return
        client = scope.get("client")
        set_actor("open", str(client[0]) if client else "unknown")
        remember_grant(settings, None, None)
        grant: KeyGrant | None = None
        if settings.auth_required:
            # The dict above keeps the last copy and FastAPI's dependency reads the
            # first; one header, so both checks judge the same key.
            if sum(1 for key, _ in raw_headers if key.lower() == b"x-api-key") > 1:
                await _reject(send, 400, "Send a single X-API-Key header.")
                return
            if repeated_sign_in_header(settings, raw_headers):
                await _reject(send, 400, "Send a single sign-in header.")
                return
            scraping = path == "/metrics" and metrics_key_matches(
                settings, headers.get(b"x-api-key")
            )
            # Through the proxy (its secret): every user shares the proxy's address, so
            # its wrong-key lockout would shut them all out for one client's stale key.
            vouched = proxy_vouched(settings, headers)
            # The scrape keeps working while an address is locked out: behind one proxy
            # every client shares that address, and the alert for the guessing is read
            # through this scrape. METRICS_KEY opens /metrics alone (doctor wants it long).
            locked = 0.0 if scraping or vouched else self._locked_out(scope, settings)
            if locked > 0:
                self._refused(scope, "locked_out")
                await _reject_rate_limited(send, locked)
                return
            if scraping:
                # METRICS_KEY: a scraper's key, good for this one route and no other.
                set_actor("metrics", str(client[0]) if client else "unknown", "metrics")
            else:
                user = signed_in_user(settings, headers)
                grant = (
                    person_grant(settings, user)
                    if user is not None
                    else key_grant(settings, headers.get(b"x-api-key"))
                )
                if grant is None and user is not None:
                    # Known to the proxy, not to this server's list: no key to guess, so
                    # nothing to lock out, and a 401 would ask them for one.
                    self._refused(scope, "unlisted")
                    await _reject(send, 403, NOT_LISTED_ERROR)
                    return
                if grant is None:
                    reason = "invalid" if headers.get(b"x-api-key") else "missing"
                    if (
                        reason == "missing"
                        and _user_header(settings)
                        and _user_header(settings) in headers
                    ):
                        # The sign-in header without the proxy's secret (or with a wrong
                        # one): a proxy misconfigured, or someone sending it themselves.
                        reason = "proxy_secret"
                    self._refused(scope, reason)
                    # Counted on every method: guessing the key is the attempt to limit —
                    # by its own limit too, so a server without RATE_LIMIT_PER_MINUTE isn't
                    # open to unlimited guesses. Not for a request the proxy vouched for.
                    wait = (
                        0.0
                        if vouched
                        else max(
                            self._rate_limited(scope, settings),
                            self._failed_key(scope, settings),
                        )
                    )
                    if wait > 0:
                        await _reject_rate_limited(send, wait)
                        return
                    await _reject(send, 401, "Missing or invalid API key.")
                    return
                if grant.level == "read" and needs_full_key(method, path):
                    self._refused(scope, "read_only")
                    await _reject(send, 403, READ_ONLY_KEY_ERROR)
                    return
                set_actor(grant.level, str(client[0]) if client else "unknown", grant.name)
                remember_grant(
                    settings, headers.get(b"x-api-key"), grant, signed_in=user is not None
                )
                if user is None and grant.name not in RESERVED_NAMES:
                    note_used(grant.name)

        if is_rate_limited(method, path):
            wait = self._rate_limited(scope, settings, grant)
            if wait > 0:
                await _reject_rate_limited(send, wait)
                return
            # A route that does more than one request's worth (a batch: a question
            # each) charges the rest from the same bucket (``charge_rate_limit``).
            scope[RATE_CHARGE_KEY] = functools.partial(
                self._rate_limited, scope, settings, grant, extra=True
            )

        limit = body_limit(method, path, settings)
        declared = headers.get(b"content-length")
        if declared is not None:
            try:
                too_large = int(declared) > limit
            except ValueError:
                await _reject(send, 400, "Invalid Content-Length header.")
                return
            if too_large:
                await _reject(send, 413, _too_large_detail(limit))
                return
            room = _spool_room(int(declared))
            if room is not None:
                await _reject(send, 507, room)
                return

        received = 0
        exceeded = False
        no_room: str | None = None
        # A body sent without Content-Length (chunked) is checked for room as it
        # arrives instead: first once it would be spooled, then every so often.
        next_room_check = _SPOOLED_PAST_BYTES if declared is None else None
        response_started = False

        async def counting_receive() -> Message:
            nonlocal received, exceeded, no_room, next_room_check
            message = await receive()
            if message["type"] == "http.request":
                received += len(message.get("body", b""))
                if received > limit:
                    exceeded = True
                    raise _BodyTooLarge
                if next_room_check is not None and received > next_room_check:
                    no_room, next_room_check = _unsized_spool_room(received)
                    if no_room is not None:
                        exceeded = True
                        raise _BodyTooLarge
            return message

        async def guarded_send(message: Message) -> None:
            nonlocal response_started
            # The app may turn our exception into its own error response (FastAPI maps
            # a body it can't read to a 400); answer with the real reason instead.
            if exceeded:
                return
            if message["type"] == "http.response.start":
                response_started = True
            await send(message)

        try:
            await self.app(scope, counting_receive, guarded_send)
        except _BodyTooLarge:
            pass
        if exceeded and not response_started:
            if no_room is not None:
                await _reject(send, 507, no_room)
            else:
                await _reject(send, 413, _too_large_detail(limit))


# A multipart body past this is spooled to the temp directory as it is received.
_SPOOLED_PAST_BYTES = 1024 * 1024


def _spool_room(declared: int) -> str | None:
    """Why a body of ``declared`` bytes can't be received (507), or None. A multipart
    upload is written to the temp directory before any route runs; in Docker that is a
    tmpfs counted against the memory limit, and a backup or migration bundle bigger
    than its room filled it — or, unsized, took the container's memory with it."""

    if declared <= _SPOOLED_PAST_BYTES:
        return None
    directory = tempfile.gettempdir()
    free = receiving_room(directory)
    if free is None or declared < free:
        return None
    return (
        f"The upload is {declared // (1024 * 1024)} MB and only {free // (1024 * 1024)} MB "
        f"are free in {directory}, where uploads are received. Point TMPDIR at a larger "
        "disk (in Docker: API_TMPDIR, by default on the data volume), then try again."
    )


def _unsized_spool_room(received: int) -> tuple[str | None, int | None]:
    """For an upload sent without Content-Length, ``received`` bytes in so far: why it
    can't be received further (507) — the temp directory is all but full — or None, and
    the byte count at which to look again (None: the room can't be read, never again).
    ``_spool_room`` checks a declared size before the body; this one, as it arrives,
    looking again once half the room left has been taken."""

    directory = tempfile.gettempdir()
    free = receiving_room(directory)
    if free is None:
        return None, None
    if free > _SPOOLED_PAST_BYTES:
        return None, received + max(_SPOOLED_PAST_BYTES, free // 2)
    return (
        f"The upload had reached {received // (1024 * 1024)} MB with less than 1 MB left "
        f"free in {directory}, where uploads are received. Point TMPDIR at a larger disk "
        "(in Docker: API_TMPDIR, by default on the data volume), then try again."
    ), None


def _too_large_detail(limit: int) -> str:
    return f"Request body is larger than the {limit}-byte limit."


async def _reject_rate_limited(send: Send, wait: float) -> None:
    rate_limited_total.inc()
    seconds = retry_after_seconds(wait)
    await _reject(
        send,
        429,
        f"Too many requests; try again in {seconds} s.",
        extra_headers=[(b"retry-after", str(seconds).encode())],
    )


async def _reject(
    send: Send,
    status: int,
    detail: str,
    extra_headers: list[tuple[bytes, bytes]] | None = None,
) -> None:
    body = json.dumps({"detail": detail}).encode()
    headers = [
        (b"content-type", b"application/json"),
        (b"content-length", str(len(body)).encode()),
        *(extra_headers or []),
    ]
    await send({"type": "http.response.start", "status": status, "headers": headers})
    await send({"type": "http.response.body", "body": body})
