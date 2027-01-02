"""Named API keys (API_KEYS_FILE): who sent a request, and which workspaces it may use.

The file is TOML, one table per key, holding the key's SHA-256 (never the key itself)::

    [[key]]
    name = "alice"
    sha256 = "9f86d081884c7d659a2feaa0c55ad015a3bf4f1b2b0b822cd15d6c15b0f00a08"
    level = "full"            # or "read": what API_READ_KEY may do
    workspaces = ["*"]        # every workspace, or names: ["default", "legal"]

``docrag new-key NAME`` prints a fresh key and its table. The file is read again
when it changes, so a key is added or revoked without a restart. API_KEY and
API_READ_KEY keep working next to it (named "full" and "read", every workspace).

Not user accounts: no passwords, sessions or sign-in — a key is still a shared secret,
now with a name and a list of workspaces.

With sign-in through a proxy (TRUSTED_HEADER_USER), a ``[[user]]`` table says what one
person may do; once there is one, only the people listed are let in::

    [[user]]
    name = "alice@example.com"  # exactly as the proxy sends it; "*": everyone else
    level = "read"
    workspaces = ["legal"]
"""

from __future__ import annotations

import hashlib
import logging
import os
import re
import secrets
import threading
import time
import tomllib
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field, replace
from datetime import UTC, date, datetime
from typing import Literal

logger = logging.getLogger(__name__)

KeyLevel = Literal["full", "read"]
ALL_WORKSPACES = "*"
DEFAULT_WORKSPACE = "default"
KEY_NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._@-]{0,63}$")
_SHA256_RE = re.compile(r"^[0-9a-f]{64}$")
_KEY_FIELDS = frozenset(
    {"name", "sha256", "level", "workspaces", "expires", "disabled", "rate_per_minute"}
)
_USER_FIELDS = _KEY_FIELDS - {"sha256"}
# The user table that stands for everyone not listed by name.
EVERYONE_ELSE = "*"
MAX_USER_NAME = 200
_MAX_HASHES = 4
# Keys one file may name: each request compares against every one of them.
MAX_KEYS = 500
# People one file may name (looked up, not compared one by one).
MAX_USERS = 10_000


class KeyFileError(ValueError):
    """API_KEYS_FILE can't be read or says something it may not."""


@dataclass(frozen=True, slots=True)
class KeyGrant:
    """A key that matched: its name, what it may do, and where (None: everywhere)."""

    name: str
    level: KeyLevel
    workspaces: frozenset[str] | None = None
    # When it stops working (epoch seconds), and its own requests per minute in place
    # of RATE_LIMIT_PER_MINUTE. None: neither.
    expires_at: float | None = None
    rate_per_minute: int | None = None

    def can_use(self, workspace: str) -> bool:
        """Whether this key may use ``workspace`` ("" is the default workspace)."""

        return self.workspaces is None or (workspace or DEFAULT_WORKSPACE) in self.workspaces

    @property
    def expired(self) -> bool:
        return self.expires_at is not None and self.expires_at <= time.time()

    @property
    def everywhere(self) -> bool:
        return self.workspaces is None


@dataclass(frozen=True, slots=True)
class KeyRing:
    entries: tuple[tuple[bytes, KeyGrant], ...] = ()
    # The [[user]] tables by name, None for one that is disabled. None instead of a
    # mapping: the file can't be read, so who may do what isn't known.
    users: Mapping[str, KeyGrant | None] | None = field(default_factory=dict)

    def person(self, name: str, level: KeyLevel) -> KeyGrant | None:
        """What the signed-in ``name`` may do, None for nothing: their own table, else
        the one for everyone else; with no people listed, ``level`` everywhere."""

        actor = f"user:{name}"
        if self.users is None:
            return None
        if not self.users:
            return KeyGrant(actor, level)
        grant = self.users.get(name, self.users.get(EVERYONE_ELSE))
        return None if grant is None or grant.expired else replace(grant, name=actor)

    def match(self, supplied: bytes) -> KeyGrant | None:
        """The grant whose key ``supplied`` is. Every entry is compared, in constant
        time, whichever matches: timing doesn't say which key (or whether any) did."""

        digest = hashlib.sha256(supplied).digest()
        found: KeyGrant | None = None
        for expected, grant in self.entries:
            if secrets.compare_digest(digest, expected) and found is None:
                found = grant
        # Expiry is judged now, not when the file was read.
        return None if found is not None and found.expired else found

    @property
    def names(self) -> list[str]:
        return list(dict.fromkeys(grant.name for _, grant in self.entries))


def hash_key(key: str) -> str:
    return hashlib.sha256(key.encode("utf-8")).hexdigest()


def new_key() -> str:
    return "drk_" + secrets.token_urlsafe(32)


def key_table(name: str, key: str, level: KeyLevel, workspaces: Iterable[str]) -> str:
    """The TOML table for API_KEYS_FILE that grants ``key``."""

    names = ", ".join(f'"{workspace}"' for workspace in workspaces)
    return (
        "[[key]]\n"
        f'name = "{name}"\n'
        f'sha256 = "{hash_key(key)}"\n'
        f'level = "{level}"\n'
        f"workspaces = [{names}]\n"
    )


def _expiry(value: object, where: str) -> float | None:
    """``expires``: a TOML date (it stops working as that day begins, UTC) or date-time
    (UTC when it names no zone)."""

    if value is None:
        return None
    if isinstance(value, datetime):
        moment = value
    elif isinstance(value, date):
        moment = datetime(value.year, value.month, value.day)
    else:
        raise KeyFileError(f"{where}: expires must be a date, e.g. expires = 2027-01-31.")
    return (moment if moment.tzinfo else moment.replace(tzinfo=UTC)).timestamp()


def parse_key_file(
    text: str, *, reserved: Iterable[str] = (), shared_hashes: Iterable[str] = ()
) -> KeyRing:
    """API_KEYS_FILE's text as a ``KeyRing``; ``KeyFileError`` saying what is wrong.
    ``shared_hashes``: API_KEY's and API_READ_KEY's SHA-256 — a file key that is one of
    them would be matched as that key, its name and workspaces silently ignored."""

    try:
        data = tomllib.loads(text)
    except tomllib.TOMLDecodeError as exc:
        raise KeyFileError(f"API_KEYS_FILE is not valid TOML: {exc}") from exc
    unknown = set(data) - {"key", "user"}
    if unknown:
        raise KeyFileError(
            f"API_KEYS_FILE: unknown table(s) {sorted(unknown)}; use [[key]] and [[user]]."
        )
    tables = data.get("key", [])
    if not isinstance(tables, list):
        raise KeyFileError("API_KEYS_FILE: write each key as a [[key]] table.")
    if len(tables) > MAX_KEYS:
        raise KeyFileError(f"API_KEYS_FILE names more than {MAX_KEYS} keys.")
    taken = set(reserved)
    hashes: set[str] = set()
    entries: list[tuple[bytes, KeyGrant]] = []
    for index, table in enumerate(tables, start=1):
        where = f"API_KEYS_FILE key {index}"
        if not isinstance(table, dict):
            raise KeyFileError(f"{where}: not a table.")
        extra = set(table) - _KEY_FIELDS
        if extra:
            raise KeyFileError(f"{where}: unknown field(s) {sorted(extra)}.")
        name = table.get("name")
        if not isinstance(name, str) or not KEY_NAME_RE.match(name):
            raise KeyFileError(f"{where}: name must be 1-64 letters, digits, '.', '_', '@' or '-'.")
        if name in taken:
            raise KeyFileError(f"{where}: the name '{name}' is used twice (or is reserved).")
        taken.add(name)
        # One hash, or the old and new one while a key is being changed.
        listed = table.get("sha256")
        given = listed if isinstance(listed, list) else [listed]
        if not 1 <= len(given) <= _MAX_HASHES:
            raise KeyFileError(f"{where} ({name}): sha256 takes 1 to {_MAX_HASHES} hashes.")
        digests: list[str] = []
        for digest in given:
            if not isinstance(digest, str) or not _SHA256_RE.match(digest.lower()):
                raise KeyFileError(f"{where} ({name}): sha256 must be 64 hex characters.")
            digest = digest.lower()
            if digest in set(shared_hashes):
                raise KeyFileError(
                    f"{where} ({name}): the same key as API_KEY or API_READ_KEY; give it its own."
                )
            if digest in hashes:
                raise KeyFileError(f"{where} ({name}): the same key is listed twice.")
            hashes.add(digest)
            digests.append(digest)
        grant = _granted(table, name, f"{where} ({name})", level="full")
        if grant is not None:
            entries.extend((bytes.fromhex(digest), grant) for digest in digests)
    return KeyRing(tuple(entries), _people(data.get("user", [])))


def _granted(
    table: Mapping[str, object], name: str, where: str, *, level: KeyLevel
) -> KeyGrant | None:
    """What a table grants ``name`` (``level`` when it names none); None when disabled."""

    given = table.get("level", level)
    if given != "full" and given != "read":
        raise KeyFileError(f'{where}: level must be "full" or "read".')
    spaces = table.get("workspaces", [ALL_WORKSPACES])
    if (
        not isinstance(spaces, list)
        or not spaces
        or not all(isinstance(space, str) and space for space in spaces)
    ):
        raise KeyFileError(f'{where}: workspaces must be a list of names, or ["*"].')
    disabled = table.get("disabled", False)
    if not isinstance(disabled, bool):
        raise KeyFileError(f"{where}: disabled must be true or false.")
    rate = table.get("rate_per_minute")
    if rate is not None and (isinstance(rate, bool) or not isinstance(rate, int) or rate < 1):
        raise KeyFileError(f"{where}: rate_per_minute must be a whole number >= 1.")
    grant = KeyGrant(
        name,
        "full" if given == "full" else "read",
        None if ALL_WORKSPACES in spaces else frozenset(spaces),
        expires_at=_expiry(table.get("expires"), where),
        rate_per_minute=rate,
    )
    return None if disabled else grant


def _people(tables: object) -> dict[str, KeyGrant | None]:
    """The ``[[user]]`` tables by name. One without a level may read: a person added in
    a hurry isn't given the corpus to change."""

    if not isinstance(tables, list):
        raise KeyFileError("API_KEYS_FILE: write each person as a [[user]] table.")
    if len(tables) > MAX_USERS:
        raise KeyFileError(f"API_KEYS_FILE names more than {MAX_USERS} people.")
    people: dict[str, KeyGrant | None] = {}
    for index, table in enumerate(tables, start=1):
        where = f"API_KEYS_FILE user {index}"
        if not isinstance(table, dict):
            raise KeyFileError(f"{where}: not a table.")
        extra = set(table) - _USER_FIELDS
        if extra:
            raise KeyFileError(f"{where}: unknown field(s) {sorted(extra)}.")
        name = table.get("name")
        if (
            not isinstance(name, str)
            or not 1 <= len(name) <= MAX_USER_NAME
            or name != name.strip()
            or not name.isprintable()
        ):
            raise KeyFileError(
                f"{where}: name must be the name the proxy sends (up to {MAX_USER_NAME} "
                'characters), or "*" for everyone else.'
            )
        if name in people:
            raise KeyFileError(f"{where}: '{name}' is listed twice.")
        people[name] = _granted(table, name, f"{where} ({name})", level="read")
    return people


_Stamp = tuple[int, int, int, int, tuple[str, ...]]


class _KeyFile:
    """API_KEYS_FILE, read again when its inode, modification or change time, or size
    changes — mtime and size alone missed a revocation that swapped one sha256 for
    another with the timestamp kept (`cp -p`, `rsync -a`); the change time can't be
    set back. A file that becomes unreadable keeps no key working (it fails closed),
    and says why."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._path = ""
        self._stamp: _Stamp | None = None
        self._ring = KeyRing()
        self._error: str | None = None

    def ring(
        self, path: str, reserved: Iterable[str] = (), shared_hashes: tuple[str, ...] = ()
    ) -> KeyRing:
        try:
            stat = os.stat(path)
            stamp = (stat.st_ino, stat.st_mtime_ns, stat.st_ctime_ns, stat.st_size, shared_hashes)
        except OSError as exc:
            return self._failed(path, None, f"API_KEYS_FILE can't be read: {exc.strerror}")
        with self._lock:
            if path == self._path and stamp == self._stamp:
                return self._ring
        try:
            with open(path, encoding="utf-8") as file:
                ring = parse_key_file(file.read(), reserved=reserved, shared_hashes=shared_hashes)
        except (OSError, UnicodeDecodeError) as exc:
            return self._failed(path, stamp, f"API_KEYS_FILE can't be read: {exc}")
        except KeyFileError as exc:
            return self._failed(path, stamp, str(exc))
        with self._lock:
            if self._path == path and self._stamp is not None:
                logger.info(
                    "API_KEYS_FILE changed: %d key(s), %d person(s).",
                    len(ring.entries),
                    len(ring.users or {}),
                )
            self._path, self._stamp, self._ring, self._error = path, stamp, ring, None
        return ring

    def _failed(self, path: str, stamp: _Stamp | None, error: str) -> KeyRing:
        with self._lock:
            if (path, stamp, error) != (self._path, self._stamp, self._error):
                logger.error(
                    "%s No key from it, nor anyone signed in, is accepted until it is fixed.",
                    error,
                )
            unknown = KeyRing(users=None)
            self._path, self._stamp, self._ring, self._error = path, stamp, unknown, error
        return unknown

    def error(self, path: str, shared_hashes: tuple[str, ...] = ()) -> str | None:
        self.ring(path, RESERVED_NAMES, shared_hashes)
        with self._lock:
            return self._error

    def clear(self) -> None:
        with self._lock:
            self._path, self._stamp, self._ring, self._error = "", None, KeyRing(), None


_key_file = _KeyFile()

# When each named key was last accepted, since this process started (for the doctor).
_last_used: dict[str, float] = {}


def note_used(name: str) -> None:
    _last_used[name] = time.time()


def last_used() -> dict[str, float]:
    return dict(_last_used)


# The names API_KEY and API_READ_KEY are known by: a file key can't take them.
RESERVED_NAMES = ("full", "read", "open", "system")


def shared_key_hashes(*keys: str) -> tuple[str, ...]:
    """The SHA-256 of each set shared key (API_KEY, API_READ_KEY)."""

    return tuple(hash_key(key) for key in keys if key)


def key_ring(path: str, shared_hashes: tuple[str, ...] = ()) -> KeyRing:
    """API_KEYS_FILE's keys (empty with no file, or one that can't be read)."""

    if not path:
        return KeyRing()
    return _key_file.ring(path, RESERVED_NAMES, shared_hashes)


def key_file_error(path: str, shared_hashes: tuple[str, ...] = ()) -> str | None:
    """Why API_KEYS_FILE gives no keys, or None when it reads."""

    return _key_file.error(path, shared_hashes) if path else None


def clear_key_file_cache() -> None:
    _key_file.clear()
