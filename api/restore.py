"""``POST /import``: restore a ``GET /export`` zip into this instance.

Each stored original is re-ingested (same chunker, same embedding model as everything
else on this server) with its tags and upload time, and the feedback rows are added
back. Vectors are never imported: a backup is meant to survive a model change.

The zip is untrusted input. Nothing is ever extracted to disk; only members named
exactly ``manifest.json``, ``feedback.jsonl``, ``registers.jsonl`` and ``originals/<a valid
upload name>`` are read, each through a capped read, so a zip bomb or a ``../`` name gets nowhere.
"""

from __future__ import annotations

import io
import logging
import lzma
import math
import random
import re
import time
import zipfile
import zlib
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import IO, Any

from fastapi import HTTPException

from api.documents import (
    DocumentError,
    DocumentSource,
    normalize_tags,
    validate_document_name,
)
from api.export import MANIFEST_VERSION
from api.feedback import FEEDBACK_KINDS, Feedback, FeedbackStore
from api.register_backup import MEMBER as REGISTERS_MEMBER
from api.register_backup import RegistersPutBack, restore_registers
from api.registers import RegisterStore
from api.schemas import (
    FEEDBACK_CITATION_NUMBER_MAX,
    FEEDBACK_CITED_FILENAMES_MAX,
    FEEDBACK_EXCERPT_MAX_CHARS,
    MAX_QUESTION_CHARS,
    MAX_REFRESH_MINUTES,
    REQUEST_FILENAME_MAX_CHARS,
    REQUEST_TRACE_ID_MAX_CHARS,
    DocumentJobAcceptedResponse,
)
from api.url_fetch import usable_validator
from api.whole_text import loads_whole
from api.workspaces import WorkspaceClosingError
from api.zip_safety import open_zip, too_many_entries

logger = logging.getLogger(__name__)

# An uploaded backup's entries, at most (each document is one, plus one per kept
# version): checked from the zip's end record before its directory is read
# (api/zip_safety.py). A backup this server wrote (BACKUP_DIR) has no such cap — it is
# as large as the corpus is.
MAX_MEMBERS = 200_000
_MANIFEST_MAX_BYTES = 64 * 1024 * 1024
_STORED_MANIFEST_MAX_BYTES = 1 << 30
_FEEDBACK_MAX_BYTES = 256 * 1024 * 1024
# A feedback row is a few KB at most (the request caps below); a longer line is junk.
_FEEDBACK_LINE_MAX_CHARS = 64 * 1024
_FEEDBACK_BATCH_ROWS = 1000
# The same limits POST /feedback enforces, so a restored row is one the API could store.
_FEEDBACK_QUESTION_MAX = MAX_QUESTION_CHARS
_FEEDBACK_EXCERPT_MAX = FEEDBACK_EXCERPT_MAX_CHARS
_FEEDBACK_CITED_MAX = FEEDBACK_CITED_FILENAMES_MAX
_FEEDBACK_FILENAME_MAX = REQUEST_FILENAME_MAX_CHARS
_FEEDBACK_ID_MAX = REQUEST_TRACE_ID_MAX_CHARS


class BackupImportError(ValueError):
    """The upload isn't a usable DocRAG backup (a 400)."""


@dataclass
class ImportOutcome:
    jobs: list[DocumentJobAcceptedResponse] = field(default_factory=list)
    deferred: list[str] = field(default_factory=list)
    skipped: list[str] = field(default_factory=list)
    missing_originals: list[str] = field(default_factory=list)
    rejected: list[str] = field(default_factory=list)
    feedback_imported: int = 0
    feedback_skipped: int = 0
    # Earlier versions of restored documents put back (a backup taken with them).
    versions_restored: int = 0
    # Originals put back for documents already indexed here without one.
    originals_added: int = 0
    # The workspace's own settings and word list as the manifest has them (unchecked).
    workspace_settings: object = None
    glossary: object = None
    registers: RegistersPutBack = field(default_factory=RegistersPutBack)


# (filename, bytes, uploaded_at, tags, source, watched_from) -> the queued job.
Enqueue = Callable[
    [str, bytes, float | None, tuple[str, ...], DocumentSource | None, str | None],
    DocumentJobAcceptedResponse,
]

# (filename, version id, bytes) -> whether the version was kept: RawDocumentStore.add_version.
KeepVersion = Callable[[str, str, bytes], bool]
# (filename, reads the backup's original) -> whether it was stored: for a document already
# indexed here whose original isn't kept.
AddOriginal = Callable[[str, Callable[[], bytes | None]], bool]
# A manifest listing more versions of one document than this is not one we wrote.
_VERSIONS_PER_DOCUMENT_MAX = 100
_VERSION_ID_RE = re.compile(r"\d{1,20}")

# A source string longer than this isn't one the server stored (MAX_URL_CHARS, or a
# response header's value): the document is restored without it.
_MAX_SOURCE_CHARS = 2048


# What reading one damaged member raises: a CRC mismatch or truncation (BadZipFile,
# EOFError, zlib.error), an encrypted member (RuntimeError), an unsupported compression
# method (NotImplementedError). The member is skipped; the rest of the import goes on —
# documents before it are already queued, and a 500 hid their job ids.
_UNREADABLE_MEMBER = (
    zipfile.BadZipFile,
    zlib.error,
    lzma.LZMAError,
    EOFError,
    RuntimeError,
    NotImplementedError,
    OSError,
)


class _UnreadableMemberError(Exception):
    pass


def _read_capped(archive: zipfile.ZipFile, info: zipfile.ZipInfo, limit: int) -> bytes | None:
    """The member's bytes, or None when it decompresses past ``limit`` (the header's
    sizes aren't trusted). ``_UnreadableMemberError`` when it can't be read at all."""

    try:
        with archive.open(info) as handle:
            data = handle.read(limit + 1)
    except _UNREADABLE_MEMBER as exc:
        logger.warning("Backup member %r could not be read: %s", info.filename, exc)
        raise _UnreadableMemberError(info.filename) from exc
    return None if len(data) > limit else data


def restore_backup(
    upload: IO[bytes],
    *,
    existing_filenames: set[str],
    max_original_bytes: int,
    has_room: Callable[[int], bool],
    enqueue: Enqueue,
    feedback_store: FeedbackStore | None,
    workspace: str = "",
    keep_version: KeepVersion | None = None,
    add_original: AddOriginal | None = None,
    stored: bool = False,
    stop: Callable[[], bool] | None = None,
    max_members: int | None = None,
    only: frozenset[str] | None = None,
    register_store: RegisterStore | None = None,
) -> ImportOutcome:
    """``stored``: one of BACKUP_DIR's own backups (written by this server), which the
    upload caps on entries and manifest size don't apply to. ``max_members``: an
    upload's entry cap when not MAX_MEMBERS (a migration bundle's backups,
    MAX_MIGRATE_MEMBERS); the manifest's cap grows with it. ``only``: just these
    documents (no feedback); a name the backup lacks is listed under ``rejected``."""

    cap = MAX_MEMBERS if max_members is None else int(max_members)
    if not stored and too_many_entries(upload, cap):
        raise BackupImportError(f"The archive has more than {cap} entries.")
    try:
        archive = open_zip(upload)
    except (zipfile.BadZipFile, OSError) as exc:
        raise BackupImportError("That file isn't a zip archive.") from exc
    with archive:
        infos = archive.infolist()
        members = {info.filename: info for info in infos}
        manifest = _manifest(archive, members, stored=stored, members_cap=cap)
        outcome = ImportOutcome()
        if only is None:
            outcome.workspace_settings = manifest.get("workspace_settings")
            outcome.glossary = manifest.get("glossary")
        stopped = False
        if only is not None:
            listed = {
                document.get("filename")
                for document in manifest["documents"]
                if isinstance(document, dict)
            }
            outcome.rejected.extend(
                f"{name} (not in this backup)" for name in sorted(only - listed)
            )
        for document in manifest["documents"]:
            # A cancelled background import: what is queued stays, nothing more is.
            if stop is not None and stop():
                stopped = True
                break
            if only is not None and (
                not isinstance(document, dict) or document.get("filename") not in only
            ):
                continue
            _restore_document(
                archive,
                members,
                document,
                outcome,
                existing_filenames=existing_filenames,
                max_original_bytes=max_original_bytes,
                has_room=has_room,
                enqueue=enqueue,
                keep_version=keep_version,
                add_original=add_original,
            )
        if (
            not stopped
            and only is None
            and feedback_store is not None
            and "feedback.jsonl" in members
        ):
            try:
                _restore_feedback(
                    archive, members["feedback.jsonl"], feedback_store, outcome, workspace
                )
            except _UNREADABLE_MEMBER as exc:
                # The rows before the damage are stored; the member is reported.
                logger.warning("Backup feedback.jsonl could not be read to the end: %s", exc)
                outcome.rejected.append("feedback.jsonl")
        if not stopped and only is None and REGISTERS_MEMBER in members:
            try:
                outcome.registers = (
                    RegistersPutBack(off=True)
                    if register_store is None
                    else restore_registers(
                        archive, members[REGISTERS_MEMBER], register_store, workspace
                    )
                )
            except _UNREADABLE_MEMBER as exc:
                # The registers before the damage are stored whole.
                logger.warning("Backup %s could not be read to the end: %s", REGISTERS_MEMBER, exc)
                outcome.rejected.append(REGISTERS_MEMBER)
    return outcome


def _manifest(
    archive: zipfile.ZipFile,
    members: dict[str, zipfile.ZipInfo],
    *,
    stored: bool = False,
    members_cap: int = MAX_MEMBERS,
) -> dict[str, Any]:
    info = members.get("manifest.json")
    # A manifest entry is a few hundred bytes: one listing more documents may be larger.
    upload_cap = max(_MANIFEST_MAX_BYTES, min(members_cap * 1024, _STORED_MANIFEST_MAX_BYTES))
    if info is None:
        raise BackupImportError("The archive has no manifest.json; is it a DocRAG backup?")
    try:
        raw = _read_capped(archive, info, _STORED_MANIFEST_MAX_BYTES if stored else upload_cap)
    except _UnreadableMemberError:
        raise BackupImportError("manifest.json in the archive is damaged or encrypted.") from None
    try:
        manifest = loads_whole(raw) if raw is not None else None
    except (ValueError, RecursionError):  # RecursionError: nested past the parser's depth
        manifest = None
    if not isinstance(manifest, dict) or not isinstance(manifest.get("documents"), list):
        raise BackupImportError("manifest.json is not a DocRAG backup manifest.")
    if manifest.get("manifest_version") != MANIFEST_VERSION:
        raise BackupImportError(
            f"Unsupported backup format version {manifest.get('manifest_version')!r}; "
            f"this server reads version {MANIFEST_VERSION}."
        )
    return manifest


def _restore_document(
    archive: zipfile.ZipFile,
    members: dict[str, zipfile.ZipInfo],
    document: object,
    outcome: ImportOutcome,
    *,
    existing_filenames: set[str],
    max_original_bytes: int,
    has_room: Callable[[int], bool],
    enqueue: Enqueue,
    keep_version: KeepVersion | None = None,
    add_original: AddOriginal | None = None,
) -> None:
    if not isinstance(document, dict) or not isinstance(document.get("filename"), str):
        return
    raw_name = document["filename"]
    try:
        filename = validate_document_name(raw_name)
    except DocumentError:
        outcome.rejected.append(raw_name)
        return
    if filename != raw_name:
        outcome.rejected.append(raw_name)
        return
    info = members.get(f"originals/{filename}")
    has_original = document.get("original") == f"originals/{filename}"
    if filename in existing_filenames:
        # Never overwrite: restoring into a live instance keeps what's there.
        outcome.skipped.append(filename)
        if add_original is not None and has_original and info is not None:
            _add_original(
                archive,
                members,
                info,
                document,
                filename,
                outcome,
                max_original_bytes,
                add_original,
                keep_version,
            )
        return
    if not has_original or info is None:
        outcome.missing_originals.append(filename)
        return
    raw_tags = document.get("tags")
    try:
        tags = (
            normalize_tags([tag for tag in raw_tags if isinstance(tag, str)])
            if isinstance(raw_tags, list)
            else ()
        )
    except DocumentError:
        # Too many or too long: this document is rejected, not the whole import —
        # the documents before it are already queued.
        outcome.rejected.append(filename)
        return
    if not has_room(min(info.file_size, max_original_bytes)):
        outcome.deferred.append(filename)
        return
    try:
        content = _read_capped(archive, info, max_original_bytes)
    except _UnreadableMemberError:
        content = None
    if content is None:
        outcome.rejected.append(filename)
        return
    try:
        outcome.jobs.append(
            enqueue(
                filename,
                content,
                _uploaded_at(document.get("uploaded_at")),
                tags,
                _source(document),
                _watched_from(document, filename),
            )
        )
        # A manifest that lists the name twice queues it once.
        existing_filenames.add(filename)
        if keep_version is not None:
            _restore_versions(
                archive, members, document, filename, outcome, max_original_bytes, keep_version
            )
    except WorkspaceClosingError:
        # The workspace is being deleted: that delete either goes through, and the
        # workspace is gone, or doesn't, and the document comes in on the next try.
        # Either way it is this document's outcome, not the whole import's.
        outcome.deferred.append(filename)
    except HTTPException as exc:
        if exc.status_code != 503:  # the indexing queue is full: deferred
            raise
        outcome.deferred.append(filename)
    except DocumentError:
        outcome.rejected.append(filename)


def _add_original(
    archive: zipfile.ZipFile,
    members: dict[str, zipfile.ZipInfo],
    info: zipfile.ZipInfo,
    document: dict[str, Any],
    filename: str,
    outcome: ImportOutcome,
    max_bytes: int,
    add_original: AddOriginal,
    keep_version: KeepVersion | None,
) -> None:
    """The original (and versions) of a document indexed here without one: an earlier
    restore that couldn't store it (originals off, a full disk) was never made good, since
    the document counted as restored."""

    def read() -> bytes | None:
        try:
            return _read_capped(archive, info, max_bytes)
        except _UnreadableMemberError:
            return None

    try:
        added = add_original(filename, read)
    except OSError:
        logger.warning("Could not put back the original of %s.", filename, exc_info=True)
        outcome.deferred.append(filename)
        return
    if not added:
        return
    outcome.originals_added += 1
    if keep_version is not None:
        _restore_versions(archive, members, document, filename, outcome, max_bytes, keep_version)


def _restore_versions(
    archive: zipfile.ZipFile,
    members: dict[str, zipfile.ZipInfo],
    document: dict[str, Any],
    filename: str,
    outcome: ImportOutcome,
    max_bytes: int,
    keep_version: KeepVersion,
) -> None:
    """Put back the earlier versions the manifest lists for a document just queued.
    A damaged or oversized one is skipped (and the version is simply not there); the
    store keeps no more than RAW_DOCUMENT_VERSIONS of them."""

    listed = document.get("versions")
    if not isinstance(listed, list):
        return
    for version in listed[:_VERSIONS_PER_DOCUMENT_MAX]:
        if not isinstance(version, str) or not _VERSION_ID_RE.fullmatch(version):
            continue
        info = members.get(f"versions/{filename}/{version}")
        if info is None:
            continue
        try:
            content = _read_capped(archive, info, max_bytes)
        except _UnreadableMemberError:
            content = None
        if content is None:
            logger.warning("Skipped a damaged version of %s in the backup.", filename)
            continue
        try:
            if keep_version(filename, version, content):
                outcome.versions_restored += 1
        except OSError:
            logger.warning("Could not put back a version of %s.", filename, exc_info=True)


def _source(document: dict[str, Any]) -> DocumentSource | None:
    """Where a URL-ingested document came from, when the manifest says so plausibly:
    an http(s) URL, with the validators only when they could be sent back (see
    ``url_fetch.usable_validator``). Anything else restores it as an upload."""

    def text(key: str) -> str | None:
        value = document.get(key)
        if isinstance(value, str) and 0 < len(value) <= _MAX_SOURCE_CHARS:
            return value
        return None

    url = text("source_url")
    if url is None or not url.lower().startswith(("http://", "https://")):
        return None
    final = text("source_final_url")
    minutes = document.get("source_refresh_minutes")
    return DocumentSource(
        url,
        usable_validator(document.get("source_etag")),
        usable_validator(document.get("source_last_modified")),
        minutes
        if isinstance(minutes, int)
        and not isinstance(minutes, bool)
        and 0 <= minutes <= MAX_REFRESH_MINUTES
        else None,
        final_url=final if final and final.lower().startswith(("http://", "https://")) else None,
    )


def _watched_from(document: dict[str, object], filename: str) -> str | None:
    """The watched folder a document came from (the folder watcher may delete it when
    its file goes), when the manifest says so plausibly — an absolute path — and the
    file is in that folder here.

    A backup restored into another instance (or after the folder changed) would
    otherwise hand its watcher documents it never saw: with WATCH_DELETE_MISSING, every
    one whose file isn't in the folder would be deleted on the first scan. A document in
    a subfolder loses the mark; the watcher stamps it again when it next indexes it."""

    value = document.get("watched_from")
    if not (isinstance(value, str) and 0 < len(value) <= 4096 and value.startswith("/")):
        return None
    try:
        present = (Path(value) / filename).is_file()
    except (OSError, ValueError):
        present = False
    return value if present else None


def _uploaded_at(value: object) -> float | None:
    """A manifest's ``uploaded_at``, if it is a real timestamp (JSON allows NaN, and
    ``true`` is an int to Python; either would end up in every chunk's payload)."""

    if isinstance(value, bool) or not isinstance(value, int | float):
        return None
    return float(value) if math.isfinite(value) else None


def _restore_feedback(
    archive: zipfile.ZipFile,
    info: zipfile.ZipInfo,
    store: FeedbackStore,
    outcome: ImportOutcome,
    workspace: str,
) -> None:
    """Add the backup's feedback rows to ``workspace``, read line by line and stored in
    batches.

    Reading the whole member and then decoding it held the file twice (up to 512 MiB);
    this holds one line and one batch.
    """

    batch: list[Feedback] = []

    def flush() -> None:
        added = store.import_rows(batch, workspace)
        outcome.feedback_imported += added
        outcome.feedback_skipped += len(batch) - added
        batch.clear()

    try:
        _read_feedback_lines(archive, info, batch, flush, outcome)
    except _UNREADABLE_MEMBER:
        if batch:
            flush()  # keep the rows read before the damage
        raise
    if batch:
        flush()


def _read_feedback_lines(
    archive: zipfile.ZipFile,
    info: zipfile.ZipInfo,
    batch: list[Feedback],
    flush: Callable[[], None],
    outcome: ImportOutcome,
) -> None:
    consumed = 0
    with (
        archive.open(info) as handle,
        # Only "\n" ends a row: a JSON string may hold a raw U+2028, which splitlines()
        # treated as a line break and so cut the row in two.
        io.TextIOWrapper(handle, encoding="utf-8", errors="replace", newline="\n") as text,
    ):
        while True:
            line = text.readline(_FEEDBACK_LINE_MAX_CHARS)
            if not line:
                break
            consumed += len(line)
            too_long = not line.endswith("\n") and len(line) >= _FEEDBACK_LINE_MAX_CHARS
            while too_long:
                rest = text.readline(_FEEDBACK_LINE_MAX_CHARS)
                consumed += len(rest)
                if not rest or rest.endswith("\n") or consumed > _FEEDBACK_MAX_BYTES:
                    break
            if consumed > _FEEDBACK_MAX_BYTES:
                logger.warning(
                    "Backup feedback.jsonl is over %d bytes; restored only the rows before it.",
                    _FEEDBACK_MAX_BYTES,
                )
                break
            row = None if too_long else _feedback_row(line)
            if row is None:
                if line.strip():
                    outcome.feedback_skipped += 1
                continue
            batch.append(row)
            if len(batch) >= _FEEDBACK_BATCH_ROWS:
                flush()


def _feedback_row(line: str) -> Feedback | None:
    """One backup line as a feedback row, or None when it isn't one ``POST /feedback``
    could have stored (a NaN timestamp used to fail the whole import in sqlite)."""

    if not line.strip():
        return None
    try:
        data = loads_whole(line)
        if not isinstance(data, dict) or data.get("rating") not in ("up", "down"):
            return None
        question = data["question"]
        excerpt = str(data.get("answer_excerpt", ""))
        row_id = str(data["id"])
        trace_id = data.get("trace_id")
        cited = data.get("cited_filenames") or []
        number = data.get("citation_source_number")
        created_at = _uploaded_at(data.get("created_at"))
        # A backup from before kinds has none: every rating then was of an answer.
        kind = data.get("kind", "question")
        if (
            kind not in FEEDBACK_KINDS
            or not isinstance(question, str)
            or not 0 < len(question) <= _FEEDBACK_QUESTION_MAX
            or len(excerpt) > _FEEDBACK_EXCERPT_MAX
            or not 0 < len(row_id) <= _FEEDBACK_ID_MAX
            or (trace_id is not None and not isinstance(trace_id, str))
            or (isinstance(trace_id, str) and len(trace_id) > _FEEDBACK_ID_MAX)
            or not isinstance(cited, list)
            or len(cited) > _FEEDBACK_CITED_MAX
            or (number is not None and (isinstance(number, bool) or not isinstance(number, int)))
            or (isinstance(number, int) and not 1 <= number <= FEEDBACK_CITATION_NUMBER_MAX)
            or created_at is None
        ):
            return None
        return Feedback(
            id=row_id,
            trace_id=trace_id,
            question=question,
            answer_excerpt=excerpt,
            cited_filenames=[
                name
                for name in cited
                if isinstance(name, str) and len(name) <= _FEEDBACK_FILENAME_MAX
            ],
            rating=data["rating"],
            citation_source_number=number,
            created_at=created_at,
            kind=kind,
            # Absent in a backup from before pass 24; anything odd is left out.
            key_name=key_name
            if isinstance(key_name := data.get("key_name"), str) and len(key_name) <= 64
            else "",
        )
    except (ValueError, KeyError, TypeError, RecursionError):
        # RecursionError: a line nested past the parser's depth is one bad row; as a
        # RuntimeError it read as a damaged member, dropping every row after it.
        return None


@dataclass
class BackupCheck:
    """What ``verify_backup`` found: what the backup holds, and what is wrong with it."""

    documents: int = 0
    originals: int = 0
    # Listed with no original (the export had none): restorable only as names.
    originals_missing: int = 0
    versions: int = 0
    feedback: bool = False
    # Damage: a member that fails its checksum, one the manifest names that isn't
    # there, a manifest that isn't a DocRAG one. Empty: the backup restores as written.
    problems: list[str] = field(default_factory=list)
    # Documents a restore would queue, and those it would refuse by its own rules (a
    # name it wouldn't store, an original past MAX_UPLOAD_BYTES, bad tags), each with
    # why ("report.pdf: larger than MAX_UPLOAD_BYTES"). Reported, not damage: ``ok``
    # still means the archive restores as written (rules tighten across releases, and
    # an intact backup isn't "damaged" for that).
    would_restore: int = 0
    rejected: list[str] = field(default_factory=list)
    # How a scheduled backup's restore drill went; None when it had none.
    drill_ok: bool | None = None
    # Whether BACKUP_COPY_COMMAND copied it; None when there was no copy to make.
    copied: bool | None = None

    @property
    def ok(self) -> bool:
        return not self.problems

    @property
    def restorable(self) -> bool:
        """Intact, and not one whose originals failed to make documents."""

        return self.ok and self.drill_ok is not False


# What a verify decompresses, at most: per member, and for the whole archive.
VERIFY_MAX_MEMBER_BYTES = 1 << 30
VERIFY_MAX_EXPANDED_BYTES = 16 << 30


def verify_backup(
    upload: IO[bytes], max_original_bytes: int | None = None, *, stored: bool = False
) -> BackupCheck:
    """Check a backup without restoring anything: the manifest, every member's checksum
    (each one read once, nothing kept), that every original and version the manifest
    lists is in the archive, and — by restore's own rules — which documents a restore
    would queue and which it would refuse (``max_original_bytes``: MAX_UPLOAD_BYTES).

    ``stored``: one of BACKUP_DIR's own backups. An upload's caps (entries, the whole
    archive's expanded size) don't apply: it is as large as the corpus it holds."""

    check = BackupCheck()
    if not stored and too_many_entries(upload, MAX_MEMBERS):
        check.problems.append(f"The archive has more than {MAX_MEMBERS} entries.")
        return check
    try:
        archive = open_zip(upload)
    except (zipfile.BadZipFile, OSError):
        check.problems.append("It isn't a zip archive.")
        return check
    with archive:
        infos = archive.infolist()
        members = {info.filename: info for info in infos}
        try:
            manifest = _manifest(archive, members, stored=stored)
        except BackupImportError as exc:
            check.problems.append(str(exc))
            return check
        sizes: dict[str, int] = {}
        damaged: set[str] = set()
        budget = sum(info.file_size for info in infos) if stored else VERIFY_MAX_EXPANDED_BYTES
        for info in infos:
            size = 0
            # Read to the size each member declares (zipfile stops there): one that
            # declares more than restore would ever read, or more than is left of the
            # budget, isn't decompressed at all — a small upload could expand for
            # hours on a request thread.
            if (
                max_original_bytes is not None
                and info.filename.startswith(("originals/", "versions/"))
                and info.file_size > max_original_bytes
            ):
                # Restore refuses it by its size alone (reported below as a refusal,
                # not damage): nothing to gain from decompressing it.
                sizes[info.filename] = info.file_size
                continue
            if info.file_size > VERIFY_MAX_MEMBER_BYTES or info.file_size > budget:
                damaged.add(info.filename)
                check.problems.append(
                    f"{info.filename} was not checked: it expands to {info.file_size} "
                    "bytes, more than a check reads."
                )
                sizes[info.filename] = 0
                continue
            budget -= info.file_size
            try:
                with archive.open(info) as handle:
                    while chunk := handle.read(1 << 20):
                        size += len(chunk)
            except _UNREADABLE_MEMBER:
                damaged.add(info.filename)
                check.problems.append(f"{info.filename} is damaged (it fails its checksum).")
            sizes[info.filename] = size
        check.feedback = "feedback.jsonl" in members
        for document in manifest["documents"]:
            if not isinstance(document, dict) or not isinstance(document.get("filename"), str):
                check.problems.append("The manifest lists an entry with no file name.")
                continue
            check.documents += 1
            original = document.get("original")
            if not original:
                check.originals_missing += 1
            elif original not in members:
                check.problems.append(f"{original} is listed but not in the archive.")
            else:
                check.originals += 1
                reason = _refused_by_restore(document, sizes, max_original_bytes)
                if reason is not None:
                    check.rejected.append(f"{document['filename']}: {reason}")
                elif original not in damaged:
                    check.would_restore += 1
            listed = document.get("versions")
            for version in listed if isinstance(listed, list) else []:
                name = f"versions/{document['filename']}/{version}"
                if not isinstance(version, str) or not _VERSION_ID_RE.fullmatch(version):
                    check.rejected.append(
                        f"{document['filename']}: a version id restore doesn't read ({version!r})"
                    )
                elif name in members:
                    check.versions += 1
                else:
                    check.problems.append(f"{name} is listed but not in the archive.")
    return check


def _refused_by_restore(
    document: dict[str, Any], sizes: dict[str, int], max_original_bytes: int | None
) -> str | None:
    """Why ``_restore_document`` would refuse a listed document whose original is in
    the archive, or None when it would queue it."""

    raw_name = document["filename"]
    try:
        filename = validate_document_name(raw_name)
    except DocumentError as exc:
        return str(exc)
    if filename != raw_name:
        return "a name the server would store differently"
    if document.get("original") != f"originals/{filename}":
        return f"its original is not at originals/{filename}"
    raw_tags = document.get("tags")
    if isinstance(raw_tags, list):
        try:
            normalize_tags([tag for tag in raw_tags if isinstance(tag, str)])
        except DocumentError as exc:
            return str(exc)
    if max_original_bytes is not None and sizes.get(document["original"], 0) > max_original_bytes:
        return "larger than MAX_UPLOAD_BYTES"
    return None


@dataclass
class DrillDocument:
    filename: str
    ok: bool
    # Passages its original makes now, and as many as the backup says it had.
    chunks: int = 0
    chunks_then: int | None = None
    error: str | None = None


@dataclass
class DrillReport:
    documents: list[DrillDocument] = field(default_factory=list)
    # Documents the backup lists, and how many of them the drill read.
    listed: int = 0
    problems: list[str] = field(default_factory=list)


def drill_backup(
    upload: IO[bytes],
    parse: Callable[[str, bytes], int],
    *,
    sample: int | None,
    max_original_bytes: int,
    stored: bool = True,
    rng: random.Random | None = None,
    budget_seconds: float | None = None,
    clock: Callable[[], float] = time.monotonic,
    originals_only: bool = False,
) -> DrillReport:
    """A restore rehearsed without restoring: ``sample`` of the backup's documents (all
    with None, at random otherwise) have their originals read and parsed and chunked as
    an upload would be (``parse``: name and bytes to the passages they make) — nothing
    is indexed or stored. Proves what verify can't: the originals still make documents
    with this server's parsers and settings."""

    report = DrillReport()
    try:
        archive = open_zip(upload)
    except (zipfile.BadZipFile, OSError):
        report.problems.append("It isn't a zip archive.")
        return report
    with archive:
        members = {info.filename: info for info in archive.infolist()}
        try:
            manifest = _manifest(archive, members, stored=stored)
        except BackupImportError as exc:
            report.problems.append(str(exc))
            return report
        documents = [
            d
            for d in manifest["documents"]
            if isinstance(d, dict) and isinstance(d.get("filename"), str)
        ]
        report.listed = len(documents)
        if originals_only:
            # Documents the backup holds no original of (indexed before RAW_DOCUMENT_DIR
            # was set, or deleted while it was written) are its ``originals_missing``,
            # reported apart: the scheduled drill failed every backup over them.
            documents = [d for d in documents if f"originals/{d['filename']}" in members]
        if sample is not None and sample < len(documents):
            documents = (rng or random.Random()).sample(documents, sample)  # noqa: S311 - a seeded sample, not a secret
        # A drill of every original (sample 0, up to 10,000) holds a request thread: past
        # its budget it stops and says how far it got, rather than running for hours.
        deadline = clock() + budget_seconds if budget_seconds else None
        for read, document in enumerate(documents):
            if deadline is not None and clock() >= deadline:
                report.problems.append(
                    f"Stopped after {budget_seconds:.0f} s with {read} of {len(documents)} "
                    "documents read: drill a smaller sample."
                )
                break
            name = str(document["filename"])
            then = document.get("chunk_count")
            info = members.get(f"originals/{name}")
            if info is None:
                report.documents.append(
                    DrillDocument(name, False, error="no original in the backup")
                )
                continue
            try:
                content = _read_capped(archive, info, max_original_bytes)
            except _UnreadableMemberError:  # what _read_capped raises for damage
                content = None
            if content is None:
                report.documents.append(
                    DrillDocument(name, False, error="its original is damaged or too large")
                )
                continue
            try:
                chunks = parse(name, content)
            except Exception as exc:  # noqa: BLE001 - one document's failure is reported
                report.documents.append(DrillDocument(name, False, error=str(exc)[:300]))
                continue
            report.documents.append(
                DrillDocument(
                    name,
                    chunks > 0,
                    chunks=chunks,
                    chunks_then=then if isinstance(then, int) else None,
                    error=None if chunks > 0 else "it makes no passages",
                )
            )
    return report
