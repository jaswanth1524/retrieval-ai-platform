"""The whole server in one file, to move it to another machine (``docrag migrate
pack|unpack``, ``GET /admin/migrate/export``, ``POST /admin/migrate/import``).

A backup (``api/export.py``) holds one workspace's documents and has every one of them
embedded again on restore. A bundle holds every workspace — its backup (originals,
earlier versions, tags, sources, ratings), its own settings, and a Qdrant snapshot of
its collection — so a server with the same embedding setup gets its index back as it
was, without embedding anything. Where a snapshot can't be used (another embedding
setup, a collection that already holds documents, a Qdrant that can't make one), the
workspace's documents are indexed from their originals instead, as a restore does.

Layout: ``manifest.json``, then per workspace ``workspaces/<name>/backup.zip`` and
``workspaces/<name>/snapshot`` (both stored, not compressed again).
"""

from __future__ import annotations

import datetime
import hashlib
import json
import logging
import shutil
import tempfile
import threading
import time
import zipfile
import zlib
from collections.abc import Callable, Iterable, Iterator, Mapping, Sequence
from pathlib import Path
from types import SimpleNamespace
from typing import IO, Any

import httpx
from qdrant_client import QdrantClient
from qdrant_client.qdrant_remote import QdrantRemote

from api.export import build_export
from api.feedback import FeedbackStore
from api.glossary import GlossaryEntry
from api.ingestion import filename_write_lock
from api.qdrant_schema import collection_metadata, forget_collection
from api.raw_documents import RawDocumentStore
from api.registers import RegisterStore
from api.repository import VectorRepository, forget_metadata
from api.restore import _MANIFEST_MAX_BYTES, BackupImportError, restore_backup
from api.schemas import DocumentJobAcceptedResponse
from api.settings import AppSettings
from api.version import app_version
from api.whole_text import loads_whole
from api.workspace_target import WorkspaceTarget
from api.workspaces import workspace_of

logger = logging.getLogger(__name__)

MIGRATE_VERSION = 1
_COPY_BLOCK = 1 << 20
# A share is at most SHARE_MAX_BYTES (2 MiB by default); well past it.
_MAX_EXTRA_LINE_BYTES = 16 * 1024 * 1024
_SNAPSHOT_TIMEOUT = httpx.Timeout(30.0, read=3600.0, write=3600.0)


class PackCancelled(Exception):
    """``pack`` was cancelled; the partial bundle is the caller's to remove."""


class MigrateError(Exception):
    """The bundle can't be written or read; the message is safe to show."""


def embedding_setup(settings: AppSettings) -> dict[str, str]:
    """What must be equal on both servers for a snapshot's vectors to be usable."""

    return {**collection_metadata(settings), "dense_size": str(settings.qdrant_dense_vector_size)}


def _snapshot_time(value: object) -> float | None:
    """A snapshot's creation time (Qdrant's naive UTC ISO string) as epoch seconds."""

    if not isinstance(value, str) or not value:
        return None
    try:
        parsed = datetime.datetime.fromisoformat(value)
    except ValueError:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=datetime.UTC)
    return parsed.timestamp()


class QdrantSnapshots:
    """Snapshots of a collection over Qdrant's REST API: the client library makes and
    lists them, but can't download one or recover from an upload."""

    def __init__(self, client: QdrantClient, settings: AppSettings) -> None:
        self._client = client
        self._base = settings.qdrant_url.rstrip("/")
        key = settings.qdrant_api_key.get_secret_value()
        self._headers = {"api-key": key} if key else {}

    def write(self, collection: str, out: IO[bytes]) -> bool:
        """Snapshot ``collection`` into ``out``; False when this Qdrant can't (the
        embedded one tests use, or a server that refuses)."""

        started = time.time()
        try:
            made = self._create(collection)
        except Exception as exc:  # noqa: BLE001 - no snapshot: the bundle works without
            logger.warning(
                "No snapshot of %s (%s): the bundle holds its originals only, and a "
                "migration from it re-embeds them.",
                collection,
                exc,
            )
            self._remove_made_since(collection, started)
            return False
        if made is None:
            return False
        url = f"{self._base}/collections/{collection}/snapshots/{made.name}"
        try:
            with httpx.stream(
                "GET", url, headers=self._headers, timeout=_SNAPSHOT_TIMEOUT
            ) as response:
                response.raise_for_status()
                for block in response.iter_bytes(_COPY_BLOCK):
                    out.write(block)
        except httpx.HTTPError as exc:
            raise MigrateError(f"Could not download the snapshot of {collection}.") from exc
        finally:
            try:
                self._client.delete_snapshot(collection_name=collection, snapshot_name=made.name)
            except Exception:  # noqa: BLE001 - left on Qdrant's disk: logged, not fatal
                logger.warning("Could not delete the snapshot %s of %s.", made.name, collection)
        return True

    def _create(self, collection: str) -> Any:
        """A new snapshot of ``collection`` (its description), or None. Against a
        server it is asked for over REST with the snapshot timeout: the shared client
        gave up after its own 5 s, while Qdrant went on to make it — a snapshot left on
        its disk per export — and the bundle went without it."""

        if not isinstance(getattr(self._client, "_client", None), QdrantRemote):
            return self._client.create_snapshot(collection_name=collection, wait=True)
        response = httpx.post(
            f"{self._base}/collections/{collection}/snapshots",
            params={"wait": "true"},
            headers=self._headers,
            timeout=_SNAPSHOT_TIMEOUT,
        )
        response.raise_for_status()
        result = response.json().get("result") or {}
        name = result.get("name") if isinstance(result, dict) else None
        return SimpleNamespace(name=name) if name else None

    def _remove_made_since(self, collection: str, started: float) -> None:
        """Delete snapshots of ``collection`` made since ``started``: one a failed or
        timed-out request may have left Qdrant making."""

        try:
            listed = self._client.list_snapshots(collection_name=collection)
        except Exception:  # noqa: BLE001 - nothing listable (embedded Qdrant): nothing made
            return
        for snapshot in listed or []:
            made_at = _snapshot_time(getattr(snapshot, "creation_time", None))
            if made_at is None or made_at < started - 5:
                continue
            try:
                self._client.delete_snapshot(
                    collection_name=collection, snapshot_name=snapshot.name
                )
                logger.info("Removed the unfinished snapshot %s of %s.", snapshot.name, collection)
            except Exception:  # noqa: BLE001 - left on Qdrant's disk: logged, not fatal
                logger.warning("Could not delete the snapshot %s of %s.", snapshot.name, collection)

    def recover(self, collection: str, snapshot: Path) -> None:
        """Replace ``collection`` with the snapshot's contents."""

        url = f"{self._base}/collections/{collection}/snapshots/upload"
        try:
            with snapshot.open("rb") as handle:
                response = httpx.post(
                    url,
                    params={"priority": "snapshot", "wait": "true"},
                    files={"snapshot": ("snapshot", handle, "application/octet-stream")},
                    headers=self._headers,
                    timeout=_SNAPSHOT_TIMEOUT,
                )
            response.raise_for_status()
        except (httpx.HTTPError, OSError) as exc:
            raise MigrateError(f"Qdrant could not recover {collection} from its snapshot.") from exc


def pack(
    settings: AppSettings,
    repository: VectorRepository,
    targets: Sequence[WorkspaceTarget],
    feedback_store: FeedbackStore | None,
    own_settings: Callable[[str], dict[str, Any]],
    snapshots: QdrantSnapshots | None,
    out: Path,
    extras: Mapping[str, Iterable[str]] | None = None,
    cancel: threading.Event | None = None,
    glossary: Callable[[str], Sequence[GlossaryEntry]] | None = None,
) -> dict[str, Any]:
    """Write the bundle to ``out``; its manifest. ``extras``: the opt-in members
    (``EXTRA_MEMBERS``) and their JSON lines. ``cancel`` set stops it between blocks
    (``PackCancelled``): a cancelled export held the export lock until it had
    written every workspace."""

    def check() -> None:
        if cancel is not None and cancel.is_set():
            raise PackCancelled

    workspaces: list[dict[str, Any]] = []
    with zipfile.ZipFile(out, "w", zipfile.ZIP_STORED, allowZip64=True) as bundle:
        for target in targets:
            check()
            name = workspace_of(target.settings) or "default"
            prefix = f"workspaces/{name}"
            stream = build_export(
                target.settings,
                repository,
                target.raw_store,
                feedback_store,
                include_versions=True,
            )
            try:
                with bundle.open(f"{prefix}/backup.zip", "w", force_zip64=True) as member:
                    for block in stream:
                        check()
                        member.write(block)
            finally:
                stream.close()
            check()
            has_snapshot = False
            if snapshots is not None:
                with bundle.open(f"{prefix}/snapshot", "w", force_zip64=True) as member:
                    has_snapshot = snapshots.write(str(target.settings.qdrant_collection), member)
            workspaces.append(
                {
                    "name": name,
                    "backup": f"{prefix}/backup.zip",
                    "snapshot": f"{prefix}/snapshot" if has_snapshot else None,
                    "settings": own_settings(workspace_of(target.settings)),
                    "glossary": [
                        [each.term, each.meaning]
                        for each in (glossary(workspace_of(target.settings)) if glossary else ())
                    ],
                    "documents": len(repository.filename_metadata(target.settings)),
                }
            )
        # Additions a server without them just doesn't read.
        for member_name, lines in (extras or {}).items():
            with bundle.open(member_name, "w", force_zip64=True) as member:
                for line in lines:
                    member.write(line.encode("utf-8") + b"\n")
        manifest = {
            "migrate_version": MIGRATE_VERSION,
            "app_version": app_version(),
            "created_at": time.time(),
            "embedding": embedding_setup(settings),
            "workspaces": workspaces,
        }
        bundle.writestr("manifest.json", json.dumps(manifest, indent=2))
    return manifest


SHARES_MEMBER = "shares.jsonl"
AUDIT_MEMBER = "audit.jsonl"
CHATS_MEMBER = "chats.jsonl"


def extra_lines(bundle: zipfile.ZipFile, member_name: str) -> Iterator[dict[str, Any]]:
    """The JSON objects of an opt-in member, one per line; a line that is too long or
    isn't an object is left out. Nothing when the bundle has no such member."""

    try:
        handle = bundle.open(member_name)
    except KeyError:
        return
    with handle:
        while line := handle.readline(_MAX_EXTRA_LINE_BYTES + 1):
            if len(line) > _MAX_EXTRA_LINE_BYTES:
                # The rest of an over-long line, so it isn't read as lines of its own.
                while line and not line.endswith(b"\n"):
                    line = handle.readline(_MAX_EXTRA_LINE_BYTES)
                continue
            try:
                value = loads_whole(line)
            except (ValueError, RecursionError):
                continue
            if isinstance(value, dict):
                yield value


def read_manifest(bundle: zipfile.ZipFile) -> dict[str, Any]:
    try:
        info = bundle.getinfo("manifest.json")
    except KeyError:
        raise MigrateError("The file has no manifest.json; is it a migration bundle?") from None
    if info.file_size > _MANIFEST_MAX_BYTES:
        raise MigrateError("The bundle's manifest.json is too large to be one.")
    try:
        manifest = loads_whole(bundle.read(info))
    except (ValueError, RuntimeError, zipfile.BadZipFile, zlib.error, EOFError, OSError):
        # RuntimeError: an encrypted member, an unsupported compression, deep nesting.
        raise MigrateError("The bundle's manifest.json can't be read.") from None
    if not isinstance(manifest, dict) or not isinstance(manifest.get("workspaces"), list):
        raise MigrateError("The bundle's manifest.json is not a migration manifest.")
    if manifest.get("migrate_version") != MIGRATE_VERSION:
        raise MigrateError(
            f"Unsupported bundle version {manifest.get('migrate_version')!r}; this server "
            f"reads version {MIGRATE_VERSION}."
        )
    return manifest


def _extract(bundle: zipfile.ZipFile, member: str, directory: Path | None) -> Path:
    """One member copied to a temporary file (a nested zip, or a snapshot to upload)."""

    declared = bundle.getinfo(member).file_size
    folder = directory or Path(tempfile.gettempdir())
    free = shutil.disk_usage(folder).free
    if declared > free:
        raise MigrateError(
            f"The bundle's {member} expands to {declared // (1024 * 1024)} MB and only "
            f"{free // (1024 * 1024)} MB are free in {folder}."
        )
    # ".zip" whatever it holds: imports.leftover sweeps "docrag-*.zip" after a crash.
    handle = tempfile.NamedTemporaryFile(
        prefix="docrag-migrate-", suffix=".zip", delete=False, dir=directory
    )
    path = Path(handle.name)
    try:
        with handle, bundle.open(member) as source:
            # Counted as it is written: a member's declared size is the bundle's word.
            written = 0
            while block := source.read(_COPY_BLOCK):
                written += len(block)
                if written > declared:
                    raise MigrateError(f"The bundle's {member} is larger than it declares.")
                handle.write(block)
    except BaseException:
        path.unlink(missing_ok=True)
        raise
    return path


def store_originals(
    backup: Path,
    raw_store: RawDocumentStore | None,
    max_bytes: int,
    feedback_store: FeedbackStore | None,
    workspace: str,
    max_members: int | None = None,
    lock_key: Callable[[str], str] | None = None,
    indexed_sha256: Callable[[str], str | None] | None = None,
    rejected: list[str] | None = None,
    registers: RegisterStore | None = None,
    notes: list[str] | None = None,
) -> int:
    """Put a backup's originals and versions straight into ``raw_store`` (when
    originals are kept here) and its ratings into ``feedback_store``, indexing nothing:
    the documents are already in the recovered index. How many originals.

    ``lock_key`` names a document's write lock (``document_key``): each original is
    stored under it, as an upload stores one, so one arriving meanwhile isn't
    overwritten half way by the bundle's. ``indexed_sha256`` (a document's indexed
    content hash) keeps one that arrived *before* the bundle's turn: when the stored
    original is what is indexed and the bundle's is not, the stored one is newer.
    ``rejected`` collects the originals refused here (too large, damaged), ``notes`` what
    became of the registers, which go into ``registers``."""

    stored = 0

    def keep(
        filename: str,
        content: bytes,
        uploaded_at: float | None,
        tags: tuple[str, ...],
        source: object,
        watched_from: str | None,
    ) -> DocumentJobAcceptedResponse:
        nonlocal stored
        if raw_store is not None:
            if lock_key is None:
                raw_store.save(filename, content)
                stored += 1
            else:
                with filename_write_lock(lock_key(filename)):
                    if not _newer_here(raw_store, filename, content, indexed_sha256):
                        raw_store.save(filename, content)
                        stored += 1
        return DocumentJobAcceptedResponse(job_id="", filename=filename, state="queued")

    with backup.open("rb") as handle:
        outcome = restore_backup(
            handle,
            existing_filenames=set(),
            max_original_bytes=max_bytes,
            has_room=lambda size: True,
            enqueue=keep,
            feedback_store=feedback_store,
            register_store=registers,
            workspace=workspace,
            keep_version=raw_store.add_version if raw_store is not None else None,
            # Inside an uploaded bundle: the upload caps apply (MAX_MIGRATE_MEMBERS).
            stored=False,
            max_members=max_members,
        )
    if rejected is not None:
        rejected.extend(outcome.rejected)
    if notes is not None:
        notes.extend(outcome.registers.notes())
    if raw_store is not None:
        # Their details (tags, sources) are in the recovered index: written beside the
        # originals at the next listing.
        raw_store.details_backfilled = False
    return stored


def _newer_here(
    raw_store: RawDocumentStore,
    filename: str,
    content: bytes,
    indexed_sha256: Callable[[str], str | None] | None,
) -> bool:
    if indexed_sha256 is None:
        return False
    indexed = indexed_sha256(filename)
    if indexed is None or indexed == hashlib.sha256(content).hexdigest():
        return False
    held = raw_store.read(filename)
    return held is not None and hashlib.sha256(held).hexdigest() == indexed


def can_use_snapshot(
    manifest: dict[str, Any], settings: AppSettings, points_here: int
) -> str | None:
    """Why a workspace's snapshot can't be recovered here, or None when it can."""

    if manifest.get("embedding") != embedding_setup(settings):
        return "the embedding setup here differs from the bundle's"
    if points_here:
        return "the workspace already holds documents here"
    return None


def recover_workspace(
    bundle: zipfile.ZipFile,
    entry: dict[str, Any],
    target: WorkspaceTarget,
    client: QdrantClient,
    snapshots: QdrantSnapshots,
    spool_directory: Path | None,
) -> None:
    """Recover ``target``'s collection from the bundle's snapshot of it (and forget
    what was cached about the collection before)."""

    snapshot = _extract(bundle, str(entry["snapshot"]), spool_directory)
    try:
        snapshots.recover(str(target.settings.qdrant_collection), snapshot)
    finally:
        snapshot.unlink(missing_ok=True)
    forget_collection(client, target.settings)
    forget_metadata(client, str(target.settings.qdrant_collection))


def backup_of(bundle: zipfile.ZipFile, entry: dict[str, Any], spool_directory: Path | None) -> Path:
    member = entry.get("backup")
    if not isinstance(member, str) or member not in bundle.namelist():
        raise BackupImportError("the bundle holds no backup of it")
    return _extract(bundle, member, spool_directory)
