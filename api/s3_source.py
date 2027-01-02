"""An S3-compatible bucket (AWS S3, MinIO, Cloudflare R2, ...) as a watched source:
S3_BUCKET's objects under S3_PREFIX are indexed into S3_WORKSPACE and kept in step as
they change, by the same watcher a folder has (``api.watch.FolderWatcher``): an object
is read once it is unchanged across two listings, re-indexed when its size or
LastModified changes, and with S3_DELETE_MISSING deleted from the index when it goes
(only documents this bucket indexed, and never after a listing that failed part way).

Requests are signed with AWS Signature Version 4 here, over the httpx the app already
has: ListObjectsV2 (every page) and GetObject, capped at MAX_UPLOAD_BYTES. Credentials
come from the settings only, go out only in the Authorization header, and are never
logged.
"""

from __future__ import annotations

import datetime as dt
import hashlib
import hmac
import logging
import re
from collections.abc import Mapping
from pathlib import Path, PurePosixPath
from urllib.parse import quote, unquote, unquote_plus, urlsplit
from xml.etree import ElementTree

import httpx

from api.documents import (
    SUPPORTED_EXTENSIONS,
    DocumentError,
    validate_document_name,
    validate_upload_filename,
)
from api.settings import AppSettings
from api.watch import FileState, FolderScan, PathFilter

logger = logging.getLogger(__name__)

_EMPTY_SHA256 = hashlib.sha256(b"").hexdigest()
_NS = "{http://s3.amazonaws.com/doc/2006-03-01/}"
# Pages read per listing at most (1000 keys each): a bucket past this is cut and the
# listing marked incomplete, so nothing is deleted on it.
MAX_LIST_PAGES = 100
MAX_LISTING_BYTES = 8 * 1024 * 1024
MAX_ERROR_BYTES = 64 * 1024
_TIMEOUT = httpx.Timeout(30.0, connect=10.0)


def stored_name(relative: str, *, keep_paths: bool) -> str | None:
    """The document name an object below the prefix is stored under, as a watched
    folder's file would be: None for an object a folder scan skips (hidden, an Office
    lock file ``~$x.docx``). ``DocumentError`` for a key no document can be named after
    (with S3_KEEP_PATHS ``a//b.pdf``; a padded or reserved name): ingest would store it
    under another name (``b.pdf``), which the next listing then misses, and
    S3_DELETE_MISSING deleted it."""

    parts = relative.split("/")
    if any(part.startswith(".") for part in parts) or parts[-1].startswith("~$"):
        return None
    wanted = relative if keep_paths else parts[-1]
    name = validate_document_name(wanted) if keep_paths else validate_upload_filename(wanted)
    if name != wanted:
        raise DocumentError("Document name is not valid.")
    return name


def _hmac(key: bytes, message: str) -> bytes:
    return hmac.new(key, message.encode("utf-8"), hashlib.sha256).digest()


def _uri_encode(value: str, *, slash: bool) -> str:
    return quote(value, safe="-_.~" + ("/" if not slash else ""))


def sign_v4(
    method: str,
    url: str,
    headers: Mapping[str, str],
    *,
    access_key: str,
    secret_key: str,
    region: str,
    service: str = "s3",
    payload_sha256: str = _EMPTY_SHA256,
    now: dt.datetime | None = None,
    session_token: str = "",
) -> dict[str, str]:
    """``headers`` plus the ones AWS Signature Version 4 needs for this request:
    ``x-amz-date``, ``x-amz-content-sha256`` (for S3), the session token if any, and
    ``Authorization``. ``url``'s path and query must be as they will be sent."""

    moment = (now or dt.datetime.now(dt.UTC)).strftime("%Y%m%dT%H%M%SZ")
    day = moment[:8]
    parts = urlsplit(url)
    signed = {key.lower(): " ".join(str(value).split()) for key, value in headers.items()}
    signed["host"] = parts.netloc
    signed["x-amz-date"] = moment
    if service == "s3":
        signed["x-amz-content-sha256"] = payload_sha256
    if session_token:
        signed["x-amz-security-token"] = session_token
    query = sorted(
        # Decoded first: the URL carries the query already percent-encoded as sent.
        (_uri_encode(unquote(key), slash=True), _uri_encode(unquote(value), slash=True))
        for key, _, value in (pair.partition("=") for pair in parts.query.split("&") if pair)
    )
    names = sorted(signed)
    canonical = "\n".join(
        [
            method.upper(),
            parts.path or "/",
            "&".join(f"{key}={value}" for key, value in query),
            "".join(f"{name}:{signed[name]}\n" for name in names),
            ";".join(names),
            payload_sha256,
        ]
    )
    scope = f"{day}/{region}/{service}/aws4_request"
    to_sign = "\n".join(
        ["AWS4-HMAC-SHA256", moment, scope, hashlib.sha256(canonical.encode()).hexdigest()]
    )
    key = _hmac(f"AWS4{secret_key}".encode(), day)
    for part in (region, service, "aws4_request"):
        key = _hmac(key, part)
    signature = hmac.new(key, to_sign.encode(), hashlib.sha256).hexdigest()
    result = {name: value for name, value in signed.items() if name != "host"}
    result["authorization"] = (
        f"AWS4-HMAC-SHA256 Credential={access_key}/{scope}, "
        f"SignedHeaders={';'.join(names)}, Signature={signature}"
    )
    return result


def _shown(key: str) -> str:
    """``key`` for a message: control characters replaced."""

    return "".join(char if char.isprintable() else "\ufffd" for char in key)


def _error_code(body: bytes) -> str:
    """The ``<Code>`` of an S3 error reply ("AccessDenied"), or "" when it has none."""

    try:
        root = ElementTree.fromstring(body)  # noqa: S314 - stdlib expat refuses entity bombs and external entities (tests/test_parser_faults.py)
    except ElementTree.ParseError:
        return ""
    code = root.findtext("Code") or root.findtext(f"{_NS}Code") or ""
    return code if re.fullmatch(r"[A-Za-z0-9]{1,64}", code) else ""


def _http_error(status: int, code: str) -> str:
    return f"HTTP {status} ({code})" if code else f"HTTP {status}"


class S3Error(OSError):
    """A request to the bucket failed (said without the credentials). An OSError, as
    an unreadable file is: the watcher retries an object it couldn't read, and a
    listing that failed is reported as incomplete, not raised out of the pass."""


class S3Source:
    """The bucket as ``FolderWatcher`` reads a source: ``scan`` lists it, ``read``
    fetches one object."""

    def __init__(self, settings: AppSettings, client: httpx.Client | None = None) -> None:
        self._endpoint = settings.s3_endpoint.rstrip("/")
        self._bucket = settings.s3_bucket.strip()
        self._prefix = settings.s3_prefix.strip().lstrip("/")
        self._region = settings.s3_region.strip() or "us-east-1"
        self._virtual = settings.s3_addressing == "virtual"
        self._access_key = settings.s3_access_key_id.strip()
        self._secret_key = settings.s3_secret_access_key.get_secret_value()
        self._token = settings.s3_session_token.get_secret_value()
        self._client = client or httpx.Client(timeout=_TIMEOUT, follow_redirects=False)
        # Every name the last complete listing held, watched or not.
        self._present: set[str] | None = None
        # The object key behind each listed name: FileState.path is a Path, which
        # rewrites a key ("a//b.pdf" to "a/b.pdf"; "/" to "\\" on Windows).
        self._keys: dict[str, str] = {}
        self.label = f"s3://{self._bucket}/{self._prefix}"
        self.owner = self.label

    def available(self) -> str | None:
        """None; a bucket is never "not a directory" (a failed listing says why)."""

        return None

    def _url(self, key: str = "", query: str = "") -> str:
        split = urlsplit(self._endpoint)
        path = "/" + _uri_encode(key, slash=False) if key else "/"
        if self._virtual:
            base = f"{split.scheme}://{self._bucket}.{split.netloc}"
        else:
            base = f"{self._endpoint}/{_uri_encode(self._bucket, slash=False)}"
            path = path if key else ""
        return f"{base}{path}" + (f"?{query}" if query else "")

    def _get(self, url: str) -> httpx.Response:
        headers = sign_v4(
            "GET",
            url,
            {},
            access_key=self._access_key,
            secret_key=self._secret_key,
            region=self._region,
            session_token=self._token,
        )
        try:
            return self._client.send(
                self._client.build_request("GET", url, headers=headers), stream=True
            )
        except httpx.HTTPError as exc:
            raise S3Error(f"{self.label}: {type(exc).__name__}") from None

    def scan(self, max_bytes: int, path_filter: PathFilter, *, keep_paths: bool) -> FolderScan:
        """Every supported object under the prefix, by stored name (its path below the
        prefix, folders kept with S3_KEEP_PATHS, else its own name)."""

        files: dict[str, FileState] = {}
        problems: list[str] = []
        present: set[str] = set()
        # Filled as pages are read, so an incomplete listing's objects read right too.
        keys: dict[str, str] = {}
        self._keys = keys
        self._present = None
        token = ""
        for _ in range(MAX_LIST_PAGES):
            # Keys come percent-encoded: one with a character XML can't hold made the
            # whole page unreadable, and nothing in the bucket was indexed.
            query = "list-type=2&encoding-type=url"
            if self._prefix:
                query += f"&prefix={quote(self._prefix, safe='')}"
            if token:
                query += f"&continuation-token={quote(token, safe='')}"
            try:
                response = self._get(self._url(query=query))
            except S3Error as exc:
                problems.append(str(exc))
                return FolderScan(files, problems, True)
            try:
                # A page of 1000 keys is ~300 KB; a reply past this isn't a listing.
                body = b""
                for chunk in response.iter_bytes():
                    body += chunk
                    if len(body) > MAX_LISTING_BYTES:
                        break
            except httpx.HTTPError:
                body = b""
            finally:
                response.close()
            if len(body) > MAX_LISTING_BYTES:
                problems.append(f"{self.label}: listing page too large")
                return FolderScan(files, problems, True)
            if response.status_code != 200:
                code = _error_code(body)
                advice = f": {_ERROR_ADVICE[code]}" if code in _ERROR_ADVICE else ""
                said = _http_error(response.status_code, code)
                problems.append(f"{self.label}: listing refused ({said}){advice}")
                return FolderScan(files, problems, True)
            try:
                root = ElementTree.fromstring(body)  # noqa: S314 - stdlib expat refuses entity bombs and external entities (tests/test_parser_faults.py)
            except ElementTree.ParseError:
                problems.append(f"{self.label}: listing unreadable")
                return FolderScan(files, problems, True)
            if root.tag != f"{_NS}ListBucketResult":
                # A 200 that isn't S3's listing (another namespace, an HTML login page
                # from a proxy) used to read as a complete, empty bucket.
                problems.append(f"{self.label}: the reply is not an S3 bucket listing")
                return FolderScan(files, problems, True)
            # Only a reply that says so is encoded. A space is "+" or "%20" and a plus
            # always "%2B" (AWS, MinIO; SeaweedFS sends both forms of a space).
            encoded = (root.findtext(f"{_NS}EncodingType") or "").lower() == "url"
            for item in root.iter(f"{_NS}Contents"):
                key = item.findtext(f"{_NS}Key") or ""
                if encoded:
                    key = unquote_plus(key)
                relative = key[len(self._prefix) :].lstrip("/")
                if not key.startswith(self._prefix) or not relative or relative.endswith("/"):
                    continue
                raw_name = relative if keep_paths else PurePosixPath(relative).name
                if PurePosixPath(relative).suffix.lower() not in SUPPORTED_EXTENSIONS:
                    present.add(raw_name)
                    continue
                try:
                    stored = stored_name(relative, keep_paths=keep_paths)
                except DocumentError as exc:
                    # Kept present under its raw name: nothing indexed is deleted for it.
                    present.add(raw_name)
                    problems.append(f"{_shown(key)}: {exc}")
                    continue
                if stored is None:
                    continue
                name = stored
                present.add(name)
                if not path_filter.keeps_path(relative):
                    continue
                try:
                    size = int(item.findtext(f"{_NS}Size") or 0)
                except ValueError:
                    size = 0  # not the service's to say: reading it stops at the limit
                if size > max_bytes:
                    problems.append(f"{_shown(key)}: larger than MAX_UPLOAD_BYTES")
                    continue
                stamp = item.findtext(f"{_NS}LastModified") or ""
                try:
                    mtime = dt.datetime.fromisoformat(stamp.replace("Z", "+00:00")).timestamp()
                except ValueError:
                    mtime = 0.0
                if name in files:
                    problems.append(f"{_shown(key)}: another object has the name {name}")
                    continue
                files[name] = FileState(Path(key), size, mtime)
                keys[str(Path(key))] = key
            if (root.findtext(f"{_NS}IsTruncated") or "").lower() != "true":
                self._present = present
                return FolderScan(files, problems, False)
            token = root.findtext(f"{_NS}NextContinuationToken") or ""
            if not token:
                break
        problems.append(f"{self.label}: listing cut at {MAX_LIST_PAGES} pages")
        return FolderScan(files, problems, True)

    def present_names(self, *, keep_paths: bool) -> set[str] | None:
        """Every name the last listing held (None unless it was complete)."""

        return self._present

    def doubts(
        self, files: dict[str, FileState], missing: list[str], *, keep_paths: bool
    ) -> dict[str, str]:
        """None: a complete listing says what the bucket holds."""

        return {}

    def finished(self) -> None:
        """Nothing is held open between passes."""

    def read(self, state: FileState, max_bytes: int) -> bytes:
        """One object's bytes, refused past ``max_bytes`` (read no further than that)."""

        key = self._keys.get(str(state.path), str(state.path))
        response = self._get(self._url(key))
        try:
            if response.status_code != 200:
                # An error is under 1 KB; only its first piece is read.
                said = next(response.iter_bytes(MAX_ERROR_BYTES), b"")
                raise OSError(
                    f"s3://{self._bucket}/{key}: "
                    f"{_http_error(response.status_code, _error_code(said))}"
                )
            chunks: list[bytes] = []
            total = 0
            for chunk in response.iter_bytes():
                total += len(chunk)
                if total > max_bytes:
                    raise OSError(f"s3://{self._bucket}/{key}: larger than MAX_UPLOAD_BYTES")
                chunks.append(chunk)
            return b"".join(chunks)
        except httpx.HTTPError as exc:
            raise OSError(f"s3://{self._bucket}/{key}: {type(exc).__name__}") from None
        finally:
            response.close()


# What an S3 error code says about the settings, in plain words (``check_bucket``, GET /watch).
_ERROR_ADVICE = {
    "SignatureDoesNotMatch": "the secret key doesn't match the access key (S3_SECRET_ACCESS_KEY)",
    "InvalidAccessKeyId": "the access key isn't known to the service (S3_ACCESS_KEY_ID)",
    "InvalidToken": "the session token is invalid or expired (S3_SESSION_TOKEN)",
    "ExpiredToken": "the session token has expired (S3_SESSION_TOKEN)",
    "NoSuchBucket": "there is no bucket of that name at this endpoint (S3_BUCKET, S3_ENDPOINT)",
    "AuthorizationHeaderMalformed": "the bucket is in another region (S3_REGION)",
    "PermanentRedirect": "the bucket is in another region or needs another endpoint "
    "(S3_REGION, S3_ENDPOINT)",
    "AccessDenied": "the key may not list the bucket (it needs s3:ListBucket and s3:GetObject)",
    "AllAccessDisabled": "access to the bucket is disabled",
    "RequestTimeTooSkewed": "this server's clock is wrong by more than a few minutes (set it, "
    "e.g. with NTP)",
}


def check_bucket(settings: AppSettings, client: httpx.Client | None = None) -> str | None:
    """What is wrong with S3_*, from one signed listing of a single key; None when the
    bucket lists. Never says the credentials themselves."""

    if client is None:
        with httpx.Client(timeout=httpx.Timeout(10.0), follow_redirects=False) as own:
            return check_bucket(settings, own)
    source = S3Source(settings, client)
    query = "list-type=2&max-keys=1"
    if source._prefix:
        query += f"&prefix={quote(source._prefix, safe='')}"
    try:
        response = source._get(source._url(query=query))
    except S3Error as exc:
        return f"the endpoint can't be reached ({exc})"
    try:
        body = response.read()[:MAX_LISTING_BYTES]
    except httpx.HTTPError:
        body = b""
    finally:
        response.close()
    try:
        root = ElementTree.fromstring(body)  # noqa: S314 - stdlib expat, as above
        if response.status_code == 200 and root.tag == f"{_NS}ListBucketResult":
            return None
    except ElementTree.ParseError:
        pass
    if response.status_code == 200:
        return "the endpoint answered with something that isn't an S3 bucket listing (S3_ENDPOINT)"
    code = _error_code(body)
    advice = _ERROR_ADVICE.get(code)
    said = f"listing refused, {_http_error(response.status_code, code)}"
    return f"{said}: {advice}" if advice else said
