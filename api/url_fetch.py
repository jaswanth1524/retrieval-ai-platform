"""Fetch a document from a URL for ``POST /documents/from-url`` (off by default).

The server makes the request, so the URL is a request *from inside* the deployment:
without a guard, ``http://169.254.169.254/`` or ``http://qdrant:6333/collections`` would
be fetched and indexed for anyone with the key to read back (SSRF). So:

- only ``http``/``https``, on any port, with no credentials in the URL;
- the host is resolved here and every address must be public (``ipaddress.is_global``)
  unless ``URL_INGEST_ALLOW_PRIVATE`` is set — including the IPv4 address inside a NAT64
  (``64:ff9b::/96``), 6to4 (``2002::/16``) or IPv4-mapped one, which reach that IPv4
  host while the IPv6 form itself can read as public;
- the connection goes to an exact address that was checked (IPv4 first, the next one
  when a connection fails) — the host name is kept for the ``Host`` header and TLS (SNI
  and certificate checks) — so a second DNS answer (rebinding) cannot swap in an
  internal one;
- redirects are followed by hand, each hop checked the same way, at most
  ``MAX_REDIRECTS``;
- the body is read in pieces and abandoned past ``MAX_UPLOAD_BYTES`` — counted after
  decoding: only gzip is asked for and decoded here, with the output capped, since a
  few kilobytes of chained gzip expand to gigabytes inside one decode call;
- the whole fetch — name lookups, connects, redirects and the body — has one deadline,
  ``URL_INGEST_TIMEOUT_SECONDS``, so a slow resolver or a server dribbling bytes can't
  hold it open: when it passes, the connection is shut down under whatever read was
  waiting (``_Watchdog``).

The name a document is stored under can come from the remote server (its
``Content-Disposition``, or the path of a URL it redirected to); ``FetchedDocument``
says so, and the route refuses such a name when it is already indexed, so a page can't
quietly replace another document by naming itself ``handbook.pdf``.
"""

from __future__ import annotations

import codecs
import email.utils
import functools
import ipaddress
import re
import socket
import ssl
import threading
import time
import zlib
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from concurrent.futures import TimeoutError as FutureTimeoutError
from dataclasses import dataclass
from email.message import Message
from pathlib import PurePosixPath
from urllib.parse import parse_qsl, unquote, urljoin, urlsplit

import httpx

from api.documents import (
    MARKUP_TEXT_EXTENSIONS,
    SUPPORTED_EXTENSIONS,
    DocumentError,
    normalize_filename,
    validate_upload_filename,
)
from api.parsers.structured import CODE_EXTENSIONS
from api.parsers.text import decode_declared
from api.settings import AppSettings

MAX_REDIRECTS = 3
MAX_URL_CHARS = 2048
_USER_AGENT = "DocRAG-url-ingest"
# The only content coding asked for: decoded here with the output capped (httpx's own
# decoders have no output limit, and it chains as many as a server lists).
_GZIP_CODINGS = frozenset({"gzip", "x-gzip"})

# What a response's type means when its URL names no supported file.
_TYPE_EXTENSIONS = {
    "application/pdf": ".pdf",
    "text/html": ".html",
    "application/xhtml+xml": ".html",
    "text/plain": ".txt",
    "text/markdown": ".md",
    "text/csv": ".csv",
    "text/tab-separated-values": ".tsv",
    "application/xml": ".xml",
    "text/xml": ".xml",
    "application/x-ndjson": ".jsonl",
    "application/jsonl": ".jsonl",
    "text/css": ".css",
    "application/epub+zip": ".epub",
    "message/rfc822": ".eml",
    "application/vnd.ms-outlook": ".msg",
    "application/vnd.openxmlformats-officedocument.wordprocessingml.document": ".docx",
    "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet": ".xlsx",
    "application/vnd.openxmlformats-officedocument.presentationml.presentation": ".pptx",
    "application/vnd.openxmlformats-officedocument.presentationml.slideshow": ".ppsx",
    "application/vnd.ms-word.document.macroenabled.12": ".docm",
    "application/vnd.ms-excel.sheet.macroenabled.12": ".xlsm",
    "application/vnd.ms-powerpoint.presentation.macroenabled.12": ".pptm",
    "application/vnd.oasis.opendocument.text": ".odt",
    "application/vnd.oasis.opendocument.spreadsheet": ".ods",
    "application/vnd.oasis.opendocument.presentation": ".odp",
    "application/x-ipynb+json": ".ipynb",
    "application/mbox": ".mbox",
    "application/rtf": ".rtf",
    "text/rtf": ".rtf",
    "text/vtt": ".vtt",
    "application/x-subrip": ".srt",
    "application/json": ".json",
    "application/yaml": ".yaml",
    "application/zip": ".zip",
    "application/x-zip-compressed": ".zip",
    "image/png": ".png",
    "image/jpeg": ".jpg",
    "image/tiff": ".tiff",
}

# A web page served at a source file's address (/index.php, a code host's
# /blob/main/README.md) is the page, not the source: indexed as what its URL names, its
# tags, scripts and hidden text became passages. Not .pdf (a sign-in page there should
# fail), .json or .csv (scripts often serve those as text/html).
_PAGE_TYPES = frozenset({"text/html", "application/xhtml+xml"})
_SOURCE_EXTENSIONS = CODE_EXTENSIONS | MARKUP_TEXT_EXTENSIONS | {".md", ".markdown", ".txt"}

# The formats whose parser decodes the file as text, and so reads the byte-order mark
# put in front of a re-encoded one. An RTF, an email or a mislabelled .docx isn't one:
# with the mark in front its own parser refused it.
_DECODED_AS_TEXT = _SOURCE_EXTENSIONS | {
    ".html", ".htm", ".xhtml", ".csv", ".tsv", ".json", ".jsonl", ".ndjson", ".xml", ".ipynb",
    ".srt", ".vtt",
}  # fmt: skip

Resolver = Callable[[str, int], list[str]]

# Name lookups run here so they can be waited on with a timeout: getaddrinfo takes
# none, and a resolver that doesn't answer blocks for as long as the system's resolver
# configuration allows. A lookup given up on still occupies its thread until then;
# the pool is small and bounded, so a resolver that hangs makes later lookups time out
# (waiting for a free thread) rather than piling up threads.
_RESOLVER_THREADS = 4
_resolver_pool = ThreadPoolExecutor(
    max_workers=_RESOLVER_THREADS, thread_name_prefix="docrag-resolve"
)

# NAT64's well-known prefix: the last 32 bits are the IPv4 host a NAT64 gateway reaches.
_NAT64 = ipaddress.IPv6Network("64:ff9b::/96")


class UrlFetchError(DocumentError):
    """The URL can't be fetched as a document (a 400, with the reason)."""


class UrlBusyError(UrlFetchError):
    """The site answered 429 or 503: not now. ``retry_after``: the seconds it asked to
    wait, when it said (a sitemap import waits; a single URL answers at once)."""

    def __init__(self, message: str, retry_after: float | None = None) -> None:
        super().__init__(message)
        self.retry_after = retry_after


def _retry_after(value: str | None) -> float | None:
    """A Retry-After header, seconds or an HTTP date, as seconds from now."""

    text = (value or "").strip()
    try:
        if text.isdigit():
            return float(int(text[:10]))
        return max(0.0, email.utils.parsedate_to_datetime(text).timestamp() - time.time())
    except (TypeError, ValueError, IndexError, OverflowError):
        return None


@dataclass(frozen=True)
class FetchedDocument:
    filename: str
    content: bytes
    final_url: str
    # The name came from the remote server (Content-Disposition, or a redirect target's
    # path), not from the request's filename or the URL it asked for.
    remote_named: bool = False
    # The server's validators, kept for a later conditional refresh.
    etag: str | None = None
    last_modified: str | None = None
    # A conditional fetch the server answered 304: nothing changed, ``content`` is empty.
    not_modified: bool = False


class BacklogFullError(Exception):
    """The ingest backlog has no room for a document this size (the route's 503)."""


# Downloads for indexing at once, across POST /documents/from-url, refresh and the
# scheduled refresh (URL_REFRESH_INTERVAL_MINUTES): each holds a thread for up to
# URL_INGEST_TIMEOUT_SECONDS and up to MAX_UPLOAD_BYTES of memory.
URL_FETCH_MAX_CONCURRENT = 4
fetch_slots = threading.BoundedSemaphore(URL_FETCH_MAX_CONCURRENT)


def resolve_host(host: str, port: int) -> list[str]:
    """Every address ``host`` resolves to (IPv4 and IPv6), in the resolver's order."""

    try:
        infos = socket.getaddrinfo(host, port, proto=socket.IPPROTO_TCP)
    except (socket.gaierror, UnicodeError) as exc:
        raise UrlFetchError(f"Cannot resolve '{host}'.") from exc
    return list(dict.fromkeys(str(info[4][0]) for info in infos))


_IPV4_COMPATIBLE = ipaddress.IPv6Network("::/96")


def _embedded_ipv4(ip: ipaddress.IPv6Address) -> ipaddress.IPv4Address | None:
    """The IPv4 host an IPv6 address really reaches, when it carries one."""

    if ip.ipv4_mapped is not None:
        return ip.ipv4_mapped
    if ip.sixtofour is not None:
        return ip.sixtofour
    if ip in _NAT64 or ip in _IPV4_COMPATIBLE:
        # NAT64, and the deprecated IPv4-compatible ::a.b.c.d (reached on a host that
        # still routes ::/96): ::7f00:1 is 127.0.0.1.
        return ipaddress.IPv4Address(int(ip) & 0xFFFFFFFF)
    return None


def is_public_address(address: str) -> bool:
    """Whether ``address`` — and any IPv4 address carried inside it — is public."""

    ip = ipaddress.ip_address(address.split("%", 1)[0])
    if not ip.is_global:
        return False
    # NAT64 of 127.0.0.1 reads as global on every Python this runs on, and 6to4 on
    # some: the IPv6 form says nothing about the IPv4 host behind it.
    embedded = _embedded_ipv4(ip) if isinstance(ip, ipaddress.IPv6Address) else None
    return embedded is None or embedded.is_global


def resolve_within(resolve: Resolver, host: str, port: int, timeout: float) -> list[str]:
    """``resolve(host, port)``, given up after ``timeout`` seconds."""

    future = _resolver_pool.submit(resolve, host, port)
    try:
        return future.result(timeout=timeout)
    except FutureTimeoutError as exc:
        future.cancel()  # still queued behind hung lookups: never runs
        raise UrlFetchError(
            f"'{host}' could not be resolved within URL_INGEST_TIMEOUT_SECONDS."
        ) from exc


def _checked_addresses(
    host: str, port: int, allow_private: bool, resolve: Resolver, timeout: float
) -> list[str]:
    """The addresses to try, IPv4 first, after checking every address the host has."""

    addresses = resolve_within(resolve, host, port, timeout)
    if not addresses:
        raise UrlFetchError(f"Cannot resolve '{host}'.")
    for address in addresses:
        try:
            public = is_public_address(address)
        except ValueError as exc:
            raise UrlFetchError(f"Cannot resolve '{host}'.") from exc
        if not allow_private and not public:
            raise UrlFetchError(
                f"'{host}' is a private, loopback or reserved address; set "
                "URL_INGEST_ALLOW_PRIVATE to fetch from the local network."
            )
    # IPv4 first (a stable sort keeps the resolver's order otherwise): plenty of hosts
    # publish an AAAA record a server without IPv6 routing can't reach.
    return sorted(addresses, key=lambda address: ":" in address)


def _validated(url: str) -> tuple[str, str, int]:
    """``(scheme, host, port)`` of a URL the fetcher will try, or a 400. The host is in
    its ASCII (IDNA) form, as DNS, the ``Host`` header and TLS SNI all need it."""

    if len(url) > MAX_URL_CHARS:
        raise UrlFetchError(f"The URL is longer than {MAX_URL_CHARS} characters.")
    # urlsplit keeps control characters that httpx then refuses with InvalidURL (not an
    # HTTPError): a 500 for the request, and one such line in a remote robots.txt or
    # sitemap failed the whole import.
    if any(ord(char) < 0x20 or ord(char) == 0x7F for char in url.strip()):
        raise UrlFetchError("The URL contains control characters.")
    try:
        parts = urlsplit(url.strip())
        hostname = parts.hostname
    except ValueError as exc:  # an unclosed "[", an invalid IPv6 literal
        raise UrlFetchError("The URL is not valid.") from exc
    try:
        port_value = parts.port
    except ValueError as exc:
        raise UrlFetchError("The URL's port is not valid.") from exc
    if parts.scheme not in ("http", "https"):
        raise UrlFetchError("Only http and https URLs can be fetched.")
    if parts.username or parts.password:
        raise UrlFetchError("A URL with credentials in it is not fetched.")
    if not hostname:
        raise UrlFetchError("The URL has no host.")
    try:
        host = hostname.encode("idna").decode("ascii") if not hostname.isascii() else hostname
    except UnicodeError as exc:
        raise UrlFetchError("The URL's host name is not valid.") from exc
    port = port_value or (443 if parts.scheme == "https" else 80)
    return parts.scheme, host, port


def can_be_fetched(url: str) -> bool:
    """Whether the fetcher would try ``url`` at all (its form, not its host's address)."""

    try:
        _validated(url)
    except UrlFetchError:
        return False
    return True


class _Watchdog:
    """Shuts the fetch's connections down when the deadline passes.

    httpx's timeouts are per operation — each read may wait the full read timeout —
    and httpcore takes the read timeout once when the body starts, so a server sending
    a byte every few seconds, or one slow read near the end, could run past the
    deadline by up to the whole timeout again. A timer fires at the deadline and shuts
    down every connection the fetch opened (httpcore hands each socket over through the
    ``trace`` request extension as it connects); the read waiting on it then fails at
    once. Shutting a socket down from another thread is safe — it is ``close`` that
    isn't, and that stays with httpcore. ``fired`` tells that failure from any other.

    The watchdog keeps a duplicate of each socket's descriptor, not the socket itself:
    TLS (``ssl_context.wrap_socket``) detaches the original, leaving it with no
    descriptor, and an https fetch was then never cut off. ``shutdown`` acts on the
    connection, not the descriptor, so the duplicate ends it whether TLS took it over
    or not, handshake included. ``cancel`` closes the duplicates.
    """

    def __init__(self, seconds: float) -> None:
        self._lock = threading.Lock()
        self._sockets: list[socket.socket] = []
        self._cancelled = False
        self.fired = False
        self._timer = threading.Timer(max(seconds, 0.0), self._fire)
        self._timer.daemon = True
        self._timer.start()

    def trace(self, event: str, info: dict[str, object]) -> None:
        if event != "connection.connect_tcp.complete":
            return
        stream = info.get("return_value")
        get_extra_info = getattr(stream, "get_extra_info", None)
        sock = get_extra_info("socket") if callable(get_extra_info) else None
        if not isinstance(sock, socket.socket):
            return
        try:
            duplicate = sock.dup()
        except OSError:
            return
        # Shut down and closed only under the lock (both are quick): a descriptor
        # closed by cancel while _fire still held it could be reused by another
        # connection in between, which _fire would then cut.
        with self._lock:
            if self._cancelled:
                duplicate.close()
                return
            self._sockets.append(duplicate)
            if self.fired:
                _shut_down(duplicate)  # connected just as the deadline passed

    def _fire(self) -> None:
        with self._lock:
            if self._cancelled:
                return
            self.fired = True
            for sock in self._sockets:
                _shut_down(sock)

    def cancel(self) -> None:
        self._timer.cancel()
        with self._lock:
            self._cancelled = True
            for sock in self._sockets:
                sock.close()
            self._sockets = []


def _shut_down(sock: socket.socket) -> None:
    try:
        sock.shutdown(socket.SHUT_RDWR)
    except OSError:
        pass  # the connection is already gone


def _pinned_request(
    client: httpx.Client,
    url: str,
    address: str,
    host: str,
    port: int,
    timeout: float,
    trace: Callable[[str, dict[str, object]], None] | None = None,
    extra_headers: dict[str, str] | None = None,
) -> httpx.Request:
    """A GET to ``address`` that still presents ``host`` (Host header, TLS SNI)."""

    parts = urlsplit(url)
    literal = f"[{address}]" if ":" in address else address
    target = parts._replace(netloc=f"{literal}:{port}").geturl()
    default_port = 443 if parts.scheme == "https" else 80
    # An IPv6 literal is bracketed in a Host header (RFC 3986), or "::1:8080" would
    # read as one address with no port.
    named = f"[{host}]" if ":" in host else host
    host_header = named if port == default_port else f"{named}:{port}"
    return client.build_request(
        "GET",
        target,
        headers={
            **(extra_headers or {}),
            "Host": host_header,
            "User-Agent": _USER_AGENT,
            "Accept": "*/*",
            "Accept-Encoding": "gzip",
        },
        extensions={"sni_hostname": host, **({"trace": trace} if trace else {})},
        timeout=httpx.Timeout(timeout),
    )


# Validators longer than this aren't kept (they are stored on every chunk).
_MAX_VALIDATOR_CHARS = 200


def usable_validator(value: object) -> str | None:
    """An ETag or Last-Modified worth keeping and sending back, or None.

    Only printable ASCII: it is sent back as a request header, which httpx encodes as
    ASCII — a server's Latin-1 ETag (or a backup's) made every later refresh of the
    document fail before it was sent.
    """

    if not isinstance(value, str) or not value or len(value) > _MAX_VALIDATOR_CHARS:
        return None
    if not all(" " <= character <= "~" for character in value):
        return None
    return value


def _conditional_headers(etag: str | None, last_modified: str | None) -> dict[str, str] | None:
    headers = {}
    if usable_validator(etag):
        headers["If-None-Match"] = str(etag)
    if usable_validator(last_modified):
        headers["If-Modified-Since"] = str(last_modified)
    return headers or None


def _with_declared_charset(body: bytes, content_type: str) -> bytes:
    """A text document re-encoded as UTF-8 (with a byte-order mark) when the server's
    Content-Type names its charset: that outranks a <meta charset> inside the page, as
    in a browser, and the parser trusts a BOM above both. Undeclared, or a charset
    Python doesn't know, or bytes that don't decode under it: left as they are."""

    media, _, params = content_type.partition(";")
    media = media.strip().lower()
    if not (media.startswith("text/") or media in ("application/xhtml+xml", "application/xml")):
        return body
    match = re.search(r"charset\s*=\s*\"?([A-Za-z0-9_.:-]+)", params, re.IGNORECASE)
    if match is None or body.startswith(codecs.BOM_UTF8):
        return body
    text = decode_declared(body, match.group(1))
    if text is None:
        return body
    # An XML declaration naming the old encoding would make an XML parser (a sitemap, a
    # feed) misread the UTF-8 bytes: it now names what they are.
    text = _XML_DECLARED_ENCODING_RE.sub(r"\1UTF-8\2", text, count=1)
    try:
        return codecs.BOM_UTF8 + text.encode("utf-8")
    except UnicodeEncodeError:  # half a surrogate pair (utf-7 can spell one)
        return body


# encoding="..." in a leading <?xml ...?> declaration (quotes kept).
_XML_DECLARED_ENCODING_RE = re.compile(
    r"""(\A\s*<\?xml[^>]*?\bencoding\s*=\s*["'])[^"']*(["'])""", re.IGNORECASE
)


def loggable_url(url: str) -> str:
    """``url`` without its query string or fragment, which can carry signed tokens."""

    try:
        return urlsplit(url)._replace(query="", fragment="").geturl()
    except ValueError:
        return "<unparseable URL>"


# A redirect to a file store signed for this one request (a release file, a cloud drive):
# another query every time, for the same file.
# Known by the parameters S3, Google, Azure and CloudFront sign with.
_SIGNATURE_PARAMS = (
    {"x-amz-signature", "x-amz-date"},
    {"x-goog-signature", "x-goog-date"},
    {"sig", "sv", "sr"},
    {"signature", "awsaccesskeyid"},
    {"signature", "googleaccessid"},
    {"signature", "key-pair-id"},
)


def _is_signed(query: str) -> bool:
    given = {key.lower() for key, _ in parse_qsl(query)}
    return any(signed <= given for signed in _SIGNATURE_PARAMS)


def final_address(url: str) -> str:
    """Where a fetch ended, as it is kept with the document: without a fragment, and
    without the query of a signed address (a secret, and different every time)."""

    try:
        parts = urlsplit(url.strip())
    except ValueError:
        return url
    return parts._replace(
        query="" if _is_signed(parts.query) else parts.query, fragment=""
    ).geturl()


def _page_of(url: str) -> tuple[str, int | None, str, str] | str:
    """What tells one page's address from another's: not http or https, the letter case
    of the host, a trailing slash, a fragment or a signature."""

    try:
        parts = urlsplit(final_address(url))
        host, port = (parts.hostname or "").rstrip("."), parts.port
    except ValueError:
        return url
    try:
        host = host.encode("idna").decode("ascii")
    except UnicodeError:
        pass
    default = 443 if parts.scheme == "https" else 80
    return host, None if port == default else port, parts.path.rstrip("/"), parts.query


def redirected_elsewhere(source_url: str, known: str | None, final_url: str) -> bool:
    """A fetch of ``source_url`` that used to end at ``known`` ended at another page: a
    sign-in page, a page that moved. Ending at ``source_url`` itself is no redirect, and
    without ``known`` (documents from before it was kept) nothing can be said."""

    return known is not None and _page_of(final_url) not in (_page_of(known), _page_of(source_url))


def _requested_name(url: str, content_type: str) -> str | None:
    """The name the requested URL itself gives (what re-adding it should replace), or
    None when it gives none DocRAG can use."""

    try:
        return choose_filename(url.strip(), content_type, None, None)
    except (DocumentError, ValueError):
        return None


def _name_from_disposition(value: str | None) -> str | None:
    """The file name a Content-Disposition gives: ``filename*`` (the real one, decoded)
    before the ASCII ``filename`` sent beside it for old clients (RFC 6266)."""

    if not value:
        return None
    message = Message()
    message["content-disposition"] = value
    names = [
        given
        for key, given in message.get_params([], "content-disposition")
        if key.lower() == "filename"
    ]
    # An encoded one is parsed into (charset, language, value).
    for given in sorted(names, key=lambda name: not isinstance(name, tuple)):
        try:
            name = email.utils.collapse_rfc2231_value(given).strip()
        except UnicodeError:  # a charset that decodes nothing ("undefined")
            continue
        if name:
            return name
    return None


def choose_filename(
    url: str,
    content_type: str,
    disposition: str | None,
    given: str | None,
    *,
    archive: bool = False,
) -> str:
    """The stored name: the one asked for, else the server's, else the URL's last path
    segment — with an extension from the content type when that names no supported one."""

    content_kind = content_type.split(";", 1)[0].strip().lower()
    candidate = (given or "").strip() or _name_from_disposition(disposition) or ""
    from_url = not candidate
    if from_url:
        path = PurePosixPath(unquote(urlsplit(url).path))
        candidate = path.name or (urlsplit(url).hostname or "document")
    candidate = re.sub(r"[\x00-\x1f/\\]+", "_", candidate)
    # A zip of documents (POST /documents/archive-from-url) is the one type accepted
    # then, and only then.
    wanted = frozenset({".zip"}) if archive else SUPPORTED_EXTENSIONS
    suffix = PurePosixPath(candidate).suffix.lower()
    page_at_source_url = from_url and content_kind in _PAGE_TYPES and suffix in _SOURCE_EXTENSIONS
    if suffix not in wanted or page_at_source_url:
        extension = _TYPE_EXTENSIONS.get(content_kind)
        # An image without the ocr extra installed: not a type this server indexes.
        if extension is None or extension not in wanted:
            raise UrlFetchError(
                f"The URL returned '{content_kind or 'no content type'}', which DocRAG "
                "can't index; name the file with a supported extension to override."
            )
        candidate = f"{candidate}{extension}"
    if archive:
        return normalize_filename(candidate)
    return validate_upload_filename(candidate)


def fetch_document(
    url: str,
    settings: AppSettings,
    *,
    filename: str | None = None,
    resolve: Resolver = resolve_host,
    transport: httpx.BaseTransport | None = None,
    has_room: Callable[[int], bool] | None = None,
    clock: Callable[[], float] = time.monotonic,
    etag: str | None = None,
    last_modified: str | None = None,
    archive: bool = False,
    same_host_redirects: bool = False,
) -> FetchedDocument:
    """Download ``url`` within the guards above; blocking (run it off the event loop).

    ``same_host_redirects``: a redirect may only go to the URL's own host, or a host
    one is a subdomain of the other (example.com and www.example.com): what an agent
    held to some hosts (MCP's DOCRAG_MCP_URL_HOSTS) asks for can't be sent elsewhere
    by an open redirect on one of them.

    ``has_room(size)`` is asked once the final response's headers are in, with its
    declared length (``MAX_UPLOAD_BYTES`` when it declares none), before any of the
    body is read: a full ingest backlog raises ``BacklogFullError`` then, rather than
    after downloading a document it can only refuse.

    ``etag``/``last_modified`` (from an earlier fetch) make it conditional: a 304
    returns a ``not_modified`` document with no content.
    """

    # ``archive``: a zip of documents, held to MAX_IMPORT_BYTES as an uploaded one is.
    limit = int(settings.max_import_bytes if archive else settings.max_upload_bytes)
    allow_private = bool(settings.url_ingest_allow_private)
    deadline = clock() + float(settings.url_ingest_timeout_seconds)
    current = url.strip()

    def remaining(host: str) -> float:
        left = deadline - clock()
        if left <= 0:
            raise UrlFetchError(f"'{host}' did not finish within URL_INGEST_TIMEOUT_SECONDS.")
        return left

    # Each lookup, connect and read gets what is left of the deadline as its timeout,
    # the body loop checks it between pieces, and the watchdog ends whatever is still
    # waiting when it passes.
    watchdog = _Watchdog(deadline - clock())
    try:
        return _fetch(
            url,
            current,
            filename,
            limit,
            allow_private,
            resolve,
            transport,
            has_room,
            remaining,
            watchdog,
            _conditional_headers(etag, last_modified),
            archive=archive,
            same_host_redirects=same_host_redirects,
        )
    except (UrlFetchError, httpx.HTTPError) as exc:
        if not watchdog.fired:
            raise
        host = urlsplit(current).hostname or "the server"
        raise UrlFetchError(f"'{host}' did not finish within URL_INGEST_TIMEOUT_SECONDS.") from exc
    finally:
        watchdog.cancel()


def _bare(url: str) -> str:
    try:
        return (urlsplit(url.strip()).hostname or "").lower().rstrip(".")
    except ValueError:
        return ""


def _related_hosts(first: str, other: str) -> bool:
    """``other`` is ``first``, or one is a subdomain of the other."""

    if not first or not other:
        return False
    return other == first or other.endswith("." + first) or first.endswith("." + other)


@functools.cache
def _tls_context() -> ssl.SSLContext:
    """The certificate store every fetch verifies against, loaded once: httpx built a
    new one per client (~3 ms: the whole CA bundle read again for each sitemap page).
    Same sources as httpx's own default (SSL_CERT_FILE, SSL_CERT_DIR, else certifi).
    Only the context is shared — each fetch still has its own client and connection,
    pinned to the address that was checked."""

    return httpx.create_ssl_context(trust_env=True)


def _fetch(
    url: str,
    current: str,
    filename: str | None,
    limit: int,
    allow_private: bool,
    resolve: Resolver,
    transport: httpx.BaseTransport | None,
    has_room: Callable[[int], bool] | None,
    remaining: Callable[[str], float],
    watchdog: _Watchdog,
    conditional: dict[str, str] | None = None,
    *,
    archive: bool = False,
    same_host_redirects: bool = False,
) -> FetchedDocument:
    with httpx.Client(follow_redirects=False, transport=transport, verify=_tls_context()) as client:
        for _ in range(MAX_REDIRECTS + 1):
            _, host, port = _validated(current)
            response = _connect(
                client,
                current,
                host,
                port,
                allow_private,
                resolve,
                remaining,
                watchdog.trace,
                conditional,
            )
            try:
                if response.status_code == 304 and conditional:
                    # Before the redirect check: httpx counts every 3xx as a redirect, 304
                    # included, and a 304 has no Location.
                    return FetchedDocument(
                        filename or "",
                        b"",
                        current,
                        etag=usable_validator(response.headers.get("etag"))
                        or conditional.get("If-None-Match"),
                        last_modified=usable_validator(response.headers.get("last-modified"))
                        or conditional.get("If-Modified-Since"),
                        not_modified=True,
                    )
                if response.is_redirect and response.status_code != 304:
                    location = response.headers.get("location")
                    if not location:
                        raise UrlFetchError("The URL redirected nowhere.")
                    try:
                        current = urljoin(current, location)
                    except ValueError as exc:
                        raise UrlFetchError("The URL redirected to an invalid URL.") from exc
                    # The first URL was validated (it was fetched); the new one is on
                    # the next pass, so a bad Location is still a UrlFetchError.
                    if same_host_redirects and not _related_hosts(_bare(url), _bare(current)):
                        raise UrlFetchError(
                            "The URL redirected to another host, which this request doesn't "
                            "allow (same_host_redirects)."
                        )
                    continue
                if response.status_code == 304 or response.status_code >= 400:
                    said = f"The URL answered {response.status_code}; nothing was fetched."
                    if response.status_code in (429, 503):
                        raise UrlBusyError(said, _retry_after(response.headers.get("retry-after")))
                    raise UrlFetchError(said)
                declared = response.headers.get("content-length")
                size = int(declared) if declared and declared.isdigit() else None
                if size is not None and size > limit:
                    raise UrlFetchError(f"The document is larger than {limit} bytes.")
                if has_room is not None and not has_room(size if size is not None else limit):
                    raise BacklogFullError
                downloaded = _read_body(response, limit, host, remaining)
                disposition = response.headers.get("content-disposition")
                name = choose_filename(
                    current,
                    response.headers.get("content-type", ""),
                    disposition,
                    filename,
                    archive=archive,
                )
                body = downloaded
                if PurePosixPath(name).suffix.lower() in _DECODED_AS_TEXT:
                    body = _with_declared_charset(
                        downloaded, response.headers.get("content-type", "")
                    )
                # Re-encoded as UTF-8, a Latin-1 or cp1252 page can grow up to 3x: past
                # the limit (the byte-order mark aside), it is kept as downloaded, so
                # what is stored and queued stays within MAX_UPLOAD_BYTES.
                if len(body) > limit + len(codecs.BOM_UTF8):
                    body = downloaded
                remote_named = not (filename or "").strip() and name != _requested_name(
                    url, response.headers.get("content-type", "")
                )
                return FetchedDocument(
                    name,
                    body,
                    current,
                    remote_named=remote_named,
                    etag=usable_validator(response.headers.get("etag")),
                    last_modified=usable_validator(response.headers.get("last-modified")),
                )
            finally:
                response.close()
    raise UrlFetchError(f"The URL redirected more than {MAX_REDIRECTS} times.")


def _connect(
    client: httpx.Client,
    url: str,
    host: str,
    port: int,
    allow_private: bool,
    resolve: Resolver,
    remaining: Callable[[str], float],
    trace: Callable[[str, dict[str, object]], None] | None = None,
    extra_headers: dict[str, str] | None = None,
) -> httpx.Response:
    """The response from the first checked address that accepts the connection."""

    addresses = _checked_addresses(host, port, allow_private, resolve, remaining(host))
    for index, address in enumerate(addresses):
        try:
            request = _pinned_request(
                client, url, address, host, port, remaining(host), trace, extra_headers
            )
        except httpx.InvalidURL as exc:  # not an HTTPError: it escaped as a 500
            raise UrlFetchError("The URL is not valid.") from exc
        try:
            return client.send(request, stream=True)
        except (httpx.ConnectError, httpx.ConnectTimeout) as exc:
            # A host with an unreachable address (often its IPv6 one) and a working
            # one: try the next, as a browser would.
            if index + 1 < len(addresses):
                continue
            if isinstance(exc, httpx.ConnectTimeout):
                raise UrlFetchError(
                    f"'{host}' did not answer within URL_INGEST_TIMEOUT_SECONDS."
                ) from exc
            raise UrlFetchError(f"Could not fetch from '{host}'.") from exc
        except httpx.TimeoutException as exc:
            raise UrlFetchError(
                f"'{host}' did not answer within URL_INGEST_TIMEOUT_SECONDS."
            ) from exc
        except httpx.HTTPError as exc:
            raise UrlFetchError(f"Could not fetch from '{host}'.") from exc
    raise UrlFetchError(f"Could not fetch from '{host}'.")  # pragma: no cover - never empty


def _content_codings(response: httpx.Response) -> list[str]:
    """The response's content codings, outermost last; identity left out."""

    value = response.headers.get("content-encoding", "")
    return [
        coding
        for coding in (part.strip().lower() for part in value.split(","))
        if coding and coding != "identity"
    ]


class _GzipBody:
    """Decodes a gzip body piece by piece within ``limit``: every member of a
    multi-member body (gzip files may be concatenated; each one's end leaves the next in
    ``unused_data``), trailing zero padding ignored, as gzip(1) does."""

    def __init__(self, limit: int, too_large: str) -> None:
        self._limit = limit
        self._too_large = too_large
        self._decoder = zlib.decompressobj(wbits=31)
        self._started = False

    def feed(self, piece: bytes, body: bytearray) -> None:
        data = piece
        while data:
            if self._decoder.eof:
                if not data.strip(b"\0"):
                    return  # padding after the last member
                self._decoder = zlib.decompressobj(wbits=31)
            self._started = True
            body.extend(self._decoder.decompress(data, self._limit - len(body) + 1))
            if self._decoder.unconsumed_tail or len(body) > self._limit:
                raise UrlFetchError(self._too_large)
            data = self._decoder.unused_data if self._decoder.eof else b""

    def complete(self) -> bool:
        """Every member ended (an empty body is complete: there was nothing to decode)."""

        return not self._started or self._decoder.eof


def _read_body(
    response: httpx.Response, limit: int, host: str, remaining: Callable[[str], float]
) -> bytes:
    """The body, decoded, abandoned past ``limit`` bytes or the deadline. A connection
    that breaks or stalls mid-body is the URL's failure (a 400 naming it), not a 500.

    The raw bytes are read and a gzip body is decoded here, each step asked for at most
    one byte past what is left of ``limit``: the limit holds for what the body expands
    to, not for what was sent. Any other coding, or gzip applied twice, is refused.
    """

    too_large = f"The document is larger than {limit} bytes."
    if response.is_stream_consumed:
        # Only an injected transport (tests) hands over a body httpx already read and
        # decoded; a network response is always still a stream here.
        if len(response.content) > limit:
            raise UrlFetchError(too_large)
        return response.content
    codings = _content_codings(response)
    if codings and (len(codings) > 1 or codings[0] not in _GZIP_CODINGS):
        raise UrlFetchError(
            f"'{host}' sent the document with an unsupported Content-Encoding "
            f"({', '.join(codings)}); nothing was fetched."
        )
    gzip = _GzipBody(limit, too_large) if codings else None
    body = bytearray()
    try:
        for piece in response.iter_raw():
            if gzip is None:
                body.extend(piece)
            else:
                gzip.feed(piece, body)
            if len(body) > limit:
                raise UrlFetchError(too_large)
            remaining(host)
        if gzip is not None and not gzip.complete():
            # No end of stream: a connection closed early, with no Content-Length for
            # httpx to notice it by. Indexing what arrived would store half a document.
            raise UrlFetchError(f"The gzip body from '{host}' was cut off; nothing was fetched.")
    except zlib.error as exc:
        raise UrlFetchError(f"The gzip body from '{host}' could not be decoded.") from exc
    except httpx.TimeoutException as exc:
        raise UrlFetchError(f"'{host}' did not finish within URL_INGEST_TIMEOUT_SECONDS.") from exc
    except httpx.HTTPError as exc:
        raise UrlFetchError(f"The download from '{host}' broke off.") from exc
    return bytes(body)
