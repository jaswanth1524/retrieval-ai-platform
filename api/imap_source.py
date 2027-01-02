"""A mailbox folder (IMAP) as a watched source: each message in IMAP_FOLDER is indexed
into IMAP_WORKSPACE as an .eml document (what is attached to it with
INDEX_EMAIL_ATTACHMENTS, as for an uploaded one), by the same watcher a folder has
(``api.watch.FolderWatcher``).

Nothing in the mailbox changes: the folder is opened with EXAMINE and messages are read
with BODY.PEEK, so none is marked as read, moved or deleted. The connection is encrypted
(IMAP_SECURITY) and the server's certificate checked. The user name and password go to the
server alone: never in a log, a status, an error or the source's label, which is why what
the server says when it refuses a sign-in (it may repeat the user) isn't passed on.

A document is named after the message's subject and a hash of what identifies it
(``message_name``), not after its number in the folder: a server renumbers a folder when it
is restored or moved (UIDVALIDITY), and every message would have been indexed again.
"""

from __future__ import annotations

import binascii
import contextlib
import datetime as dt
import hashlib
import imaplib
import logging
import re
import ssl
import time
from collections.abc import Callable, Iterable, Iterator
from email import policy
from email.parser import BytesHeaderParser
from pathlib import Path
from typing import Any, NamedTuple

from api.backoff import doubled_wait
from api.documents import DocumentError, validate_upload_filename
from api.settings import AppSettings
from api.watch import FileState, FolderScan, PathFilter

logger = logging.getLogger(__name__)

# Messages listed at most, newest first: past it the listing counts as incomplete, so
# nothing is deleted on it.
MAX_MESSAGES = 50_000
# Messages whose headers are asked for in one command.
_BATCH = 200
_TIMEOUT_SECONDS = 30.0
# After a refused sign-in the next tries come ever later: a wrong password sent every few
# minutes gets an account locked.
_MAX_REFUSED_WAIT_SECONDS = 3600.0
_SUBJECT_BYTES = 150
_MONTHS = "Jan Feb Mar Apr May Jun Jul Aug Sep Oct Nov Dec".split()
_IDENTITY = ("message-id", "subject", "from", "date")
_HEADERS = f"BODY.PEEK[HEADER.FIELDS ({' '.join(_IDENTITY).upper()})]"


class MailboxError(OSError):
    """Something about the mailbox, in our words: safe for logs, statuses and doctor."""


class Message(NamedTuple):
    """One message as listed: its number in the folder, its document's name, and the size
    and arrival time a change is told by."""

    uid: int
    name: str
    size: int
    arrived: float


def folder_argument(folder: str) -> str:
    """``folder`` as a command takes it: quoted, and in the modified UTF-7 mailbox names
    are written in (RFC 3501 5.1.3)."""

    encoded: list[str] = []
    for ascii_run, other in re.findall(r"([ -~]+)|([^ -~]+)", folder):
        if ascii_run:
            encoded.append(ascii_run.replace("&", "&-"))
        else:
            base64_run = binascii.b2a_base64(other.encode("utf-16-be"), newline=False)
            encoded.append("&" + base64_run.decode("ascii").rstrip("=").replace("/", ",") + "-")
    return _quoted("".join(encoded))


def _quoted(value: str) -> str:
    return '"' + value.replace("\\", "\\\\").replace('"', '\\"') + '"'


def search_date(day: dt.date) -> str:
    """A date as SEARCH takes it: in English, whatever this server's locale."""

    return f"{day.day}-{_MONTHS[day.month - 1]}-{day.year}"


def arrival_time(text: str) -> float | None:
    """INTERNALDATE ("17-Jul-1996 02:44:25 -0700") as epoch seconds; None if it isn't one.
    Not ``imaplib.Internaldate2tuple``, which goes through this server's local time: the
    watcher compares times exactly, and a clock change would index every message again."""

    match = re.fullmatch(
        r"\s*(\d{1,2})-([A-Za-z]{3})-(\d{4}) (\d\d):(\d\d):(\d\d) ([+-])(\d\d)(\d\d)\s*", text
    )
    if match is None or match[2].title() not in _MONTHS:
        return None
    offset = dt.timedelta(hours=int(match[8]), minutes=int(match[9]))
    try:
        when = dt.datetime(
            int(match[3]),
            _MONTHS.index(match[2].title()) + 1,
            int(match[1]),
            int(match[4]),
            int(match[5]),
            min(int(match[6]), 59),
            tzinfo=dt.timezone(-offset if match[7] == "-" else offset),
        )
    except ValueError:
        return None
    return when.timestamp()


def message_name(headers: bytes, size: int, arrived: float) -> str:
    """The document name of a message: its subject, readable, and a hash of its
    Message-ID, subject, sender and date, the same wherever the message is kept. One
    without a Message-ID adds its size and arrival time."""

    parsed = BytesHeaderParser(policy=policy.default).parsebytes(headers)
    values: dict[str, str] = {}
    for field in _IDENTITY:
        try:
            value = str(parsed.get(field) or "")
        except Exception:  # noqa: BLE001 - a header too malformed to decode: many types
            value = next((str(v) for key, v in parsed.raw_items() if key.lower() == field), "")
        values[field] = " ".join(value.split())
    identity = [values[field] for field in _IDENTITY]
    if not values["message-id"]:
        identity += [str(size), str(int(arrived))]
    digest = hashlib.sha256("\n".join(identity).encode("utf-8", "replace")).hexdigest()[:12]
    subject = re.sub(r"[^\w .,()+&@#%=-]+", " ", values["subject"])
    subject = " ".join(subject.split()).strip(" .-")
    subject = subject.encode("utf-8", "ignore")[:_SUBJECT_BYTES].decode("utf-8", "ignore").strip()
    for name in (f"{subject or 'No subject'} {digest}.eml", f"Message {digest}.eml"):
        with contextlib.suppress(DocumentError):
            if validate_upload_filename(name) == name:
                return name
    raise AssertionError("a hash is always a valid name")  # pragma: no cover


def _fetched(data: Iterable[Any]) -> Iterator[tuple[str, bytes]]:
    """A FETCH reply as (its attributes, its literal), one per message. imaplib gives a
    message with a literal as a tuple and what follows it as bytes, and a server may put
    the attributes on either side, or slip in lines nobody asked for."""

    text, literal = "", b""
    for item in data:
        if isinstance(item, tuple):
            if text:
                yield text, literal
            text, literal = item[0].decode("latin-1"), item[1]
        elif isinstance(item, bytes):
            line = item.decode("latin-1")
            if re.match(r"\d+ \(", line):
                if text:
                    yield text, literal
                text, literal = line, b""
            else:
                text += " " + line
    if text:
        yield text, literal


def _number(attribute: str, text: str) -> int | None:
    match = re.search(rf"(?<![\w.]){re.escape(attribute)} (\d+)", text)
    return int(match[1]) if match else None


class ImapSource:
    """The mailbox folder as ``FolderWatcher`` reads a source: ``scan`` lists it, ``read``
    fetches one message. One connection a pass, closed when the pass is over."""

    def __init__(
        self, settings: AppSettings, connect: Callable[[], imaplib.IMAP4] | None = None
    ) -> None:
        self._host = settings.imap_host.strip()
        self._port = settings.imap_port
        self._security = settings.imap_security
        self._user = settings.imap_user.get_secret_value().strip()
        self._password = settings.imap_password.get_secret_value()
        self._folder = settings.imap_folder.strip() or "INBOX"
        self._since_days = settings.imap_since_days
        self._interval = float(settings.imap_interval_seconds)
        self._connect = connect or self._open
        self._connection: imaplib.IMAP4 | None = None
        # What the folder's numbers mean (they are its own only while this stays the same).
        self._validity: str | None = None
        # Each message's listing by its number, so a pass asks for new ones only.
        self._messages: dict[int, Message] = {}
        # The number behind each listed name.
        self._uids: dict[str, int] = {}
        # Lost in this pass: every other read would wait out the same timeout.
        self._lost = False
        self._refusals = 0
        self._refused_until = 0.0
        self.label = f"imap://{self._host}/{self._folder}"
        # Which documents are this source's to delete: another account's on the same
        # server aren't, and the label can't say whose mailbox it is.
        whose = hashlib.sha256(f"{self._host}\n{self._user}".encode()).hexdigest()[:12]
        self.owner = f"{self.label}#{whose}"

    # -- the connection ------------------------------------------------------------

    def _open(self) -> imaplib.IMAP4:
        if self._security == "tls":
            # The context named: without one imaplib doesn't check the certificate.
            return imaplib.IMAP4_SSL(
                self._host,
                self._port,
                ssl_context=ssl.create_default_context(),
                timeout=_TIMEOUT_SECONDS,
            )
        connection = imaplib.IMAP4(self._host, self._port, timeout=_TIMEOUT_SECONDS)
        if self._security == "starttls":
            try:
                connection.starttls(ssl.create_default_context())
            except BaseException:
                with contextlib.suppress(Exception):
                    connection.shutdown()
                raise
        return connection

    def _sign_in(self, connection: imaplib.IMAP4) -> None:
        capabilities = {str(name).upper() for name in connection.capabilities}
        try:
            if "AUTH=PLAIN" in capabilities:
                # Takes any character; LOGIN's arguments are ASCII.
                secret = f"\0{self._user}\0{self._password}".encode()
                connection.authenticate("PLAIN", lambda _challenge: secret)
            elif "LOGINDISABLED" in capabilities:
                raise MailboxError(f"{self.label}: the server takes no password sign-in")
            else:
                typ, _ = connection._simple_command(
                    "LOGIN", _quoted(self._user), _quoted(self._password)
                )
                if typ != "OK":
                    raise imaplib.IMAP4.error
                connection.state = "AUTH"
        except imaplib.IMAP4.abort:
            raise
        except imaplib.IMAP4.error:
            self._refusals += 1
            wait = doubled_wait(self._interval, self._refusals - 1, _MAX_REFUSED_WAIT_SECONDS)
            self._refused_until = time.monotonic() + wait
            raise MailboxError(
                f"{self.label}: sign-in refused (IMAP_USER, IMAP_PASSWORD; many providers "
                "need an app password, and some take none)"
            ) from None
        except UnicodeEncodeError:
            raise MailboxError(
                f"{self.label}: the server takes only ASCII user names and passwords"
            ) from None
        self._refusals = 0

    def _session(self) -> imaplib.IMAP4:
        """The pass's connection, signed in with the folder open read-only."""

        if self._connection is not None:
            return self._connection
        wait = self._refused_until - time.monotonic()
        if wait > 0:
            raise MailboxError(
                f"{self.label}: sign-in was refused (IMAP_USER, IMAP_PASSWORD); trying again "
                f"later, as repeated refusals lock accounts"
            )
        connection: imaplib.IMAP4 | None = None
        try:
            connection = self._connect()
            self._sign_in(connection)
            typ, _ = connection.select(folder_argument(self._folder), readonly=True)
            if typ != "OK":
                raise MailboxError(f"{self.label}: no such folder, or not to be read (IMAP_FOLDER)")
            validity = connection.response("UIDVALIDITY")[1][0]
        except BaseException as exc:
            if connection is not None:
                with contextlib.suppress(Exception):
                    connection.shutdown()
            if isinstance(exc, MailboxError) or not isinstance(exc, _FAILURES):
                raise
            raise self._said(exc) from None
        said = validity.decode("latin-1") if isinstance(validity, bytes) else ""
        if said != self._validity:
            self._messages, self._uids = {}, {}
            self._validity = said
        self._connection = connection
        return connection

    def _said(self, exc: BaseException) -> MailboxError:
        """A failure in our words: the server's own may repeat the user."""

        if isinstance(exc, ssl.SSLCertVerificationError):
            reason = getattr(exc, "verify_message", "") or "not valid"
            return MailboxError(
                f"{self.label}: the server's certificate isn't trusted ({reason}); for a "
                "private one, name its authority's file in SSL_CERT_FILE"
            )
        if isinstance(exc, ssl.SSLError):
            return MailboxError(
                f"{self.label}: no encrypted connection on port {self._port} "
                "(IMAP_PORT, IMAP_SECURITY)"
            )
        if isinstance(exc, TimeoutError):
            return MailboxError(f"{self.label}: no answer in time")
        if isinstance(exc, imaplib.IMAP4.abort):
            return MailboxError(f"{self.label}: the connection was lost")
        if isinstance(exc, imaplib.IMAP4.error):
            return MailboxError(f"{self.label}: the server refused a command")
        return MailboxError(f"{self.label}: can't be reached ({type(exc).__name__})")

    def finished(self) -> None:
        """The pass is over: signed out, rather than a connection held for the interval."""

        connection, self._connection = self._connection, None
        self._lost = False
        if connection is not None:
            with contextlib.suppress(Exception):
                connection.logout()
            with contextlib.suppress(Exception):
                connection.shutdown()

    def _drop(self) -> None:
        connection, self._connection = self._connection, None
        if connection is not None:
            with contextlib.suppress(Exception):
                connection.shutdown()

    def _command(self, *args: str) -> list[Any]:
        """One UID command's reply. ``MailboxError`` for anything else."""

        connection = self._session()
        try:
            typ, data = connection.uid(*args)
        except _FAILURES as exc:
            self._drop()
            raise self._said(exc) from None
        if typ != "OK":
            raise MailboxError(f"{self.label}: the server refused to list or read it")
        return list(data)

    # -- listing -------------------------------------------------------------------

    def _search(self, *criteria: str) -> list[int]:
        found: set[int] = set()
        for line in self._command("SEARCH", "UNDELETED", *criteria):
            if isinstance(line, bytes):
                found.update(int(number) for number in line.split() if number.isdigit())
        return sorted(found)

    def _listed(self, uids: list[int]) -> dict[str, Message]:
        """The messages behind ``uids``, by name. Of two copies of one message the first
        in the folder is the document, every time: picked by order of arrival in a reply,
        they would take turns."""

        unknown = [uid for uid in uids if uid not in self._messages]
        for start in range(0, len(unknown), _BATCH):
            batch = ",".join(map(str, unknown[start : start + _BATCH]))
            reply = self._command("FETCH", batch, f"(UID RFC822.SIZE INTERNALDATE {_HEADERS})")
            for text, headers in _fetched(reply):
                uid, size = _number("UID", text), _number("RFC822.SIZE", text)
                date = re.search(r'INTERNALDATE "([^"]*)"', text)
                arrived = arrival_time(date[1]) if date else None
                if uid is None or size is None or arrived is None:
                    continue
                name = message_name(headers, size, arrived)
                self._messages[uid] = Message(uid, name, size, arrived)
        by_name: dict[str, Message] = {}
        for uid in uids:
            # Not there: gone between the two commands, or a reply that can't be read.
            if (message := self._messages.get(uid)) is not None:
                by_name.setdefault(message.name, message)
        return by_name

    def available(self) -> str | None:
        """None; a mailbox is never "not a directory" (a failed listing says why)."""

        return None

    def scan(self, max_bytes: int, path_filter: PathFilter, *, keep_paths: bool) -> FolderScan:
        """Every message that came in the last IMAP_SINCE_DAYS, newest first."""

        problems: list[str] = []
        criteria: list[str] = []
        if self._since_days:
            # The server compares days in its own time zone: one more, so none is missed.
            first = dt.datetime.now(dt.UTC).date() - dt.timedelta(days=self._since_days + 1)
            criteria = ["SINCE", search_date(first)]
        try:
            uids = self._search(*criteria)
            if cut := len(uids) > MAX_MESSAGES:
                uids = uids[-MAX_MESSAGES:]
                problems.append(
                    f"{self.label}: more than {MAX_MESSAGES} messages; only the newest are "
                    "indexed (lower IMAP_SINCE_DAYS, or watch a smaller folder)"
                )
            messages = self._listed(uids)
        except MailboxError as exc:
            self._lost = True
            return FolderScan({}, [*problems, str(exc)], True)
        files: dict[str, FileState] = {}
        for message in sorted(messages.values(), key=lambda m: m.uid, reverse=True):
            if message.size > max_bytes:
                problems.append(f"{message.name} (larger than MAX_UPLOAD_BYTES)")
                continue
            files[message.name] = FileState(Path(message.name), message.size, message.arrived)
        self._uids = {message.name: message.uid for message in messages.values()}
        return FolderScan(files, problems, cut)

    def present_names(self, *, keep_paths: bool) -> set[str] | None:
        """Every message in the folder, however old: one past IMAP_SINCE_DAYS keeps its
        document. None when they can't all be listed."""

        try:
            uids = self._search()
            if len(uids) > MAX_MESSAGES:
                return None
            names = set(self._listed(uids))
        except MailboxError:
            return None
        if any(uid not in self._messages for uid in uids):
            return None
        here = set(uids)
        self._messages = {uid: m for uid, m in self._messages.items() if uid in here}
        return names

    def doubts(
        self, files: dict[str, FileState], missing: list[str], *, keep_paths: bool
    ) -> dict[str, str]:
        """None: a complete listing says what the folder holds."""

        return {}

    # -- reading -------------------------------------------------------------------

    def read(self, state: FileState, max_bytes: int) -> bytes:
        """One message as it was sent, refused past ``max_bytes`` (read no further)."""

        name = str(state.path)
        uid = self._uids.get(name)
        if uid is None:
            raise MailboxError(f"{self.label}: {name} is no longer listed")
        if self._lost:
            raise MailboxError(f"{self.label}: the connection was lost")
        validity = self._validity
        wanted = f"(UID BODY.PEEK[]<0.{max_bytes + 1}>)"
        try:
            try:
                reply = self._command("FETCH", str(uid), wanted)
            except MailboxError:
                if self._connection is not None:  # refused this message, not lost
                    raise
                self._session()
                if self._validity != validity:
                    raise MailboxError(f"{self.label}: the folder was renumbered") from None
                reply = self._command("FETCH", str(uid), wanted)
        except MailboxError:
            self._lost = self._connection is None
            raise
        content = next((body for text, body in _fetched(reply) if _number("UID", text) == uid), b"")
        if not content:
            raise MailboxError(f"{self.label}: {name} is no longer in the folder")
        if len(content) > max_bytes:
            raise MailboxError(f"{self.label}: {name} is larger than MAX_UPLOAD_BYTES")
        return content


# What a connection fails with: none of imaplib's own errors is an OSError.
_FAILURES = (OSError, imaplib.IMAP4.error, EOFError, ValueError, IndexError)


def check_mailbox(
    settings: AppSettings, connect: Callable[[], imaplib.IMAP4] | None = None
) -> str | None:
    """What is wrong with IMAP_*, from one sign-in that opens the folder; None when it
    opens. Never says the user or the password."""

    source = ImapSource(settings, connect)
    try:
        source._session()
    except MailboxError as exc:
        return str(exc)
    finally:
        source.finished()
    return None
