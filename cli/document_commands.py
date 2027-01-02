"""``docrag`` commands that add, sync, read and change documents, and their jobs."""

from __future__ import annotations

import argparse
import contextlib
import fnmatch
import functools
import hashlib
import io
import json
import os
import re
import sys
import time
import unicodedata
from collections.abc import Callable, Sequence
from pathlib import Path
from typing import Any, TextIO

from cli.client import (
    FINISHED_JOB_STATES,
    MISSING_BATCH,
    DocragClient,
    DocragError,
    _sendable,
    calculated_text,
)
from cli.common import _NOT_GIVEN, _follow_import, _job_error, _wait_limit


def _matches(relative: str, patterns: Sequence[str]) -> bool:
    """A pattern without "/" matches the file name, one with "/" the path under the
    directory given (as the server's WATCH_INCLUDE / WATCH_EXCLUDE do)."""

    name = relative.rsplit("/", 1)[-1]
    return any(
        fnmatch.fnmatchcase(relative if "/" in pattern else name, pattern) for pattern in patterns
    )


def ingestible(
    paths: Sequence[Path],
    extensions: set[str],
    *,
    include: Sequence[str] = (),
    exclude: Sequence[str] = (),
    follow_symlinks: bool = False,
) -> tuple[list[Path], list[Path]]:
    """Files to upload under ``paths`` (directories walked recursively, sorted) and the
    ones skipped for an unsupported type. Dotfiles and dot-directories inside a walked
    directory are ignored; a file named on the command line is always considered.
    ``include`` / ``exclude`` glob patterns choose files (left out silently), and an
    excluded directory name leaves its whole tree out. A symbolic link met while
    walking is left out unless ``follow_symlinks``: a folder holding
    ``notes.txt -> ~/.ssh/id_rsa`` would otherwise upload the key (the server's folder
    watcher refuses them too)."""

    found: list[Path] = []
    skipped: list[Path] = []
    for path in paths:
        if path.is_dir():
            candidates = sorted(
                p
                for p in path.rglob("*")
                if p.is_file()
                and (follow_symlinks or not p.is_symlink())
                and not any(part.startswith(".") for part in p.relative_to(path).parts)
                and not any(
                    _matches("/".join(p.relative_to(path).parts[: depth + 1]), exclude)
                    for depth in range(len(p.relative_to(path).parts) - 1)
                )
            )
            relative = {p: p.relative_to(path).as_posix() for p in candidates}
        else:
            candidates = [path]
            relative = {path: path.name}
        for candidate in candidates:
            where = relative[candidate]
            if (include and not _matches(where, include)) or _matches(where, exclude):
                continue
            if candidate.suffix.lower() in extensions:
                found.append(candidate)
            else:
                skipped.append(candidate)
    return found, skipped


def document_names(
    files: Sequence[Path], roots: Sequence[Path], keep_paths: bool
) -> dict[Path, str]:
    """The name each file is stored under: its base name, or with ``keep_paths`` its
    path under the folder named on the command line that holds it (``reports/q1.pdf``;
    a file named on its own keeps its base name)."""

    names: dict[Path, str] = {}
    folders = [root for root in roots if root.is_dir()]
    for path in files:
        name = path.name
        if keep_paths:
            for root in folders:
                try:
                    name = path.relative_to(root).as_posix()
                    break
                except ValueError:
                    continue
        names[path] = name
    return names


def stored_name_key(name: str) -> str:
    """The server keeps only a file's basename, and refuses (or, without stored
    originals, conflates) names that differ only by letter case or Unicode form."""

    return unicodedata.normalize("NFC", name.strip()).casefold()


def cmd_documents(client: DocragClient, args: argparse.Namespace, out: TextIO) -> int:
    listing = client.documents()
    if args.json:
        print(json.dumps(listing), file=out)
        return 0
    counts = listing.get("chunk_counts", {})
    for name in listing.get("filenames", []):
        print(f"{name}\t{counts.get(name, '?')} chunks", file=out)
    return 0


def cmd_ingest(client: DocragClient, args: argparse.Namespace, out: TextIO) -> int:
    """Upload and follow several files at a time (``DocragClient.index_files``): the
    server indexes them side by side instead of one file after another."""

    paths = [Path(p) for p in args.paths]
    missing = [p for p in paths if not p.exists()]
    if missing:
        print(f"error: not found: {', '.join(map(str, missing))}", file=sys.stderr)
        return 2
    archives = [p for p in paths if p.is_file() and p.suffix.lower() == ".zip"]
    paths = [p for p in paths if p not in archives]
    config = client.config()
    extensions = {ext.lower() for ext in config.get("supported_extensions", [])}
    max_bytes = config.get("max_upload_bytes")
    files, unsupported = ingestible(
        paths,
        extensions,
        include=args.include or (),
        exclude=args.exclude or (),
        follow_symlinks=bool(getattr(args, "follow_symlinks", False)),
    )
    # A zip found while walking a directory is sent as an archive too, as one named on
    # the command line is (it used to be skipped as an unsupported type).
    archives += [p for p in unsupported if p.suffix.lower() == ".zip"]
    unsupported = [p for p in unsupported if p.suffix.lower() != ".zip"]
    text = None if args.json else out
    skipped: list[dict[str, str]] = []
    failed: list[dict[str, str]] = []
    indexed: list[dict[str, Any]] = []
    queued_in_background: list[dict[str, Any]] = []

    def skip(path: Path, reason: str) -> None:
        skipped.append({"path": str(path), "reason": reason})
        if text:
            print(f"skip  {path} ({reason})", file=text)

    def fail(path: Path, error: str) -> None:
        failed.append({"path": str(path), "error": error})
        if text:
            print(f"fail  {path}: {error}", file=text)

    for path in unsupported:
        skip(path, "unsupported type")
    uploads: list[Path] = []
    first_of: dict[str, Path] = {}
    given = getattr(args, "names", None)
    names: dict[Path, str] = (
        {path: given.get(str(path), path.name) for path in files}
        if given is not None
        else document_names(files, paths, bool(getattr(args, "keep_paths", False)))
    )
    for path in files:
        try:
            size = path.stat().st_size
        except OSError as exc:
            fail(path, f"cannot read it ({exc.strerror or exc})")
            continue
        if isinstance(max_bytes, int) and size > max_bytes:
            skip(path, f"too large: {size} bytes, the limit is {max_bytes}")
            continue
        # Same basename from two folders: the second upload would replace the first.
        first = first_of.setdefault(stored_name_key(names[path]), path)
        if first is not path:
            skip(path, f"another file is already indexed as {names[first]}: {first}")
            continue
        uploads.append(path)
    if getattr(args, "skip_unchanged", False) and uploads:
        cache = HashCache()
        unchanged = _unchanged_on_server(client, uploads, cache, names)
        cache.save()
        for path in uploads:
            if path in unchanged:
                skip(path, "unchanged: already indexed with these bytes")
        uploads = [path for path in uploads if path not in unchanged]

    # Which files the server took (cmd_sync reads it): indexed, or still on their way.
    landed: set[Path] = getattr(args, "landed", set())

    def finished(path: Path, status: dict[str, Any]) -> None:
        if status.get("state") != "done":
            fail(path, _job_error(status))
            return
        landed.add(path)
        result = status.get("result") or {}
        chunks = result.get("chunks_ingested", status.get("chunks_done"))
        warnings = [str(warning) for warning in result.get("warnings") or []]
        indexed.append(
            {
                "path": str(path),
                "filename": status.get("filename"),
                "chunks": chunks,
                **({"warnings": warnings} if warnings else {}),
            }
        )
        if text:
            print(f"ok    {path} → {status.get('filename')} ({chunks} chunks)", file=text)
            # What the server left out or couldn't read.
            for warning in warnings:
                print(f"      note: {warning}", file=text)

    statuses = client.index_files(
        uploads,
        timeout=_wait_limit(args),
        on_finished=finished,
        tags=args.tag or (),
        names={path: names[path] for path in uploads if names[path] != path.name},
    )
    for path, status in statuses.items():
        if status.get("state") not in FINISHED_JOB_STATES:
            fail(path, _job_error(status))
            if status.get("state") != "not_sent":
                landed.add(path)  # accepted: it goes on indexing after --timeout
    # A zip named on the command line: the server indexes each document in it.
    for archive in archives:
        try:
            report = client.upload_archive(
                archive,
                tags=args.tag or (),
                background=args.background,
                keep_paths=bool(getattr(args, "keep_paths", False)),
            )
        except DocragError as exc:
            # One zip refused (too large, not a zip): the others still go, and the
            # summary still counts what was indexed.
            fail(archive, str(exc))
            continue
        if args.background:
            _follow_archive_import(client, args, archive, report, fail, queued_in_background, text)
            continue
        for item in report.get("skipped", []):
            skip(Path(f"{archive}:{item.get('name')}"), str(item.get("reason")))
        for name in report.get("deferred", []):
            fail(Path(f"{archive}:{name}"), "the indexing queue was full; ingest the zip again")
        member = {
            job["job_id"]: Path(f"{archive}:{job.get('filename', '')}")
            for job in report.get("jobs", [])
        }
        waited = client.wait_for_jobs(
            list(member),
            timeout=_wait_limit(args),
            on_finished=functools.partial(_finished_member, member, finished),
        )
        for job_id, status in waited.items():
            if status.get("state") not in FINISHED_JOB_STATES:
                fail(member[job_id], _job_error(status))
    queued = sum(item["queued"] for item in queued_in_background)
    if args.json:
        report_json: dict[str, Any] = {"indexed": indexed, "failed": failed, "skipped": skipped}
        if queued_in_background:
            report_json["queued_in_background"] = queued_in_background
        print(json.dumps(report_json), file=out)
    else:
        background = f", {queued} queued from zips (`docrag jobs` follows them)" if queued else ""
        print(
            f"{len(indexed)} indexed, {len(failed)} failed, {len(skipped)} skipped{background}",
            file=out,
        )
    return 1 if failed else 0


def _follow_archive_import(
    client: DocragClient,
    args: argparse.Namespace,
    archive: Path,
    started: dict[str, Any],
    fail: Callable[[Path, str], None],
    queued_in_background: list[dict[str, Any]],
    text: TextIO | None,
) -> None:
    """``ingest --background``: wait until the server is through with a zip (its documents
    queued as room frees, nothing deferred, and their jobs ended)."""

    import_id = started.get("import_id")
    if not import_id:
        fail(archive, "the server didn't start a background import (too old?)")
        return
    try:
        status = client.wait_for_import(import_id, timeout=_wait_limit(args))
    except DocragError as exc:
        fail(archive, str(exc))
        return
    for problem in status.get("problems", []):
        fail(archive, str(problem))
    if status.get("state") != "done":
        fail(archive, f"the import ended {status.get('state')}")
    queued_in_background.append(
        {
            "path": str(archive),
            "import_id": import_id,
            "queued": int(status.get("queued", 0)),
            "indexed": int(status.get("indexed", 0)),
            "skipped": int(status.get("skipped", 0)),
        }
    )
    if text:
        print(
            f"ok    {archive}: {status.get('queued', 0)} queued, "
            f"{status.get('skipped', 0)} skipped",
            file=text,
        )


# Tags are at most 40 characters: "sync:", the folder's name (cut to fit) and a short
# digest of its full path.
_SYNC_TAG_PREFIX = "sync:"


_MAX_TAG_CHARS = 40


_SYNC_DIGEST_CHARS = 8


def _utf8(name: str) -> str:
    """``name`` with ``?`` for what isn't UTF-8 in it (a folder's name on Linux)."""

    return name.encode("utf-8", "replace").decode("utf-8")


def legacy_sync_tag(directory: Path) -> str:
    """The tag earlier versions used: the folder's name alone, which two folders of the
    same name shared (so one's --delete removed the other's documents)."""

    name = _utf8(directory.resolve().name or "root")
    return (_SYNC_TAG_PREFIX + name)[:_MAX_TAG_CHARS]


def sync_tag(directory: Path) -> str:
    """The tag ``docrag sync`` marks a folder's documents with (what --delete may
    remove): the folder's name and a digest of its resolved path, so ``~/a/docs`` and
    ``~/b/docs`` each have their own."""

    resolved = directory.resolve()
    digest = hashlib.sha256(str(resolved).encode("utf-8", "surrogatepass")).hexdigest()[
        :_SYNC_DIGEST_CHARS
    ]
    room = _MAX_TAG_CHARS - len(_SYNC_TAG_PREFIX) - len(digest) - 1
    # A folder name that isn't UTF-8 (Linux) can't be sent as it is; the digest tells it apart.
    name = _utf8(resolved.name or "root").lower()[:room]
    return f"{_SYNC_TAG_PREFIX}{name}-{digest}"


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for block in iter(lambda: handle.read(1 << 20), b""):
            digest.update(block)
    return digest.hexdigest()


class HashCache:
    """SHA-256 of local files remembered between runs, by path, size and modification
    time: a sync of a large folder hashes only what changed since the last one. Kept in
    the user's cache directory; a file it can't read or write is simply not used."""

    _MAX_ENTRIES = 200_000

    def __init__(self, path: Path | None = None) -> None:
        self._path = path if path is not None else self._default_path()
        self._entries: dict[str, list[Any]] = {}
        self._dirty = False
        try:
            loaded = json.loads(self._path.read_text(encoding="utf-8"))
            if isinstance(loaded, dict):
                self._entries = {k: v for k, v in loaded.items() if isinstance(v, list)}
        except (OSError, ValueError):
            pass

    @staticmethod
    def _default_path() -> Path:
        base = os.environ.get("XDG_CACHE_HOME") or str(Path.home() / ".cache")
        return Path(base) / "docrag" / "hashes.json"

    def sha256(self, path: Path) -> str:
        stat = path.stat()
        key = str(path.resolve())
        entry = self._entries.get(key)
        if entry and entry[:2] == [stat.st_size, stat.st_mtime_ns] and len(entry) == 3:
            return str(entry[2])
        digest = _sha256(path)
        self._entries[key] = [stat.st_size, stat.st_mtime_ns, digest]
        self._dirty = True
        return digest

    def save(self) -> None:
        if not self._dirty:
            return
        if len(self._entries) > self._MAX_ENTRIES:
            self._entries = dict(list(self._entries.items())[-self._MAX_ENTRIES :])
        try:
            self._path.parent.mkdir(parents=True, exist_ok=True)
            partial = self._path.with_suffix(".json.part")
            partial.write_text(json.dumps(self._entries), encoding="utf-8")
            os.replace(partial, self._path)
        except OSError:
            pass


def _unchanged_on_server(
    client: DocragClient,
    files: list[Path],
    cache: HashCache,
    names: dict[Path, str] | None = None,
) -> set[Path]:
    """The files the server already holds under their name with exactly these bytes
    (``POST /documents/missing``, a batch at a time). A server without that route (or
    a file that can't be read) leaves everything to be sent."""

    def name_of(path: Path) -> str:
        return (names or {}).get(path, path.name)

    hashed: list[tuple[Path, str]] = []
    for path in files:
        try:
            _sendable(name_of(path))
            hashed.append((path, cache.sha256(path)))
        except (OSError, DocragError):  # its own upload says what is wrong with it
            continue
    unchanged: set[Path] = set()
    for start in range(0, len(hashed), MISSING_BATCH):
        batch = hashed[start : start + MISSING_BATCH]
        try:
            missing = set(client.missing([(name_of(path), digest) for path, digest in batch]))
        except DocragError:
            return set()
        unchanged.update(path for path, _ in batch if name_of(path) not in missing)
    return unchanged


def _spelled_on_disk(directory: Path, name: str, keep_paths: bool) -> bool:
    """Whether a file under ``directory`` has this name in exactly these letters: on a
    disk that ignores case, asking for the old spelling of a renamed file finds it."""

    wanted = unicodedata.normalize("NFC", name)
    return any(
        unicodedata.normalize(
            "NFC", path.relative_to(directory).as_posix() if keep_paths else path.name
        )
        == wanted
        for path in directory.rglob("*")
    )


def _names_on_disk(directory: Path, keep_paths: bool = False) -> tuple[set[str], list[str]]:
    """The name of every file under ``directory``, whatever its type or the filters say
    (what --delete must not remove); and the folders that couldn't be read, whose files
    are not known to be gone (``rglob`` passed over them without a word)."""

    names: set[str] = set()
    unreadable: list[str] = []

    def note(error: OSError) -> None:
        unreadable.append(str(error.filename or directory))

    for folder, subfolders, files in os.walk(directory, onerror=note):
        here = Path(folder)
        links = [name for name in subfolders if (here / name).is_symlink()]
        for name in [*files, *links]:
            path = here / name
            names.add(
                stored_name_key(path.relative_to(directory).as_posix() if keep_paths else name)
            )
    return names, unreadable


def cmd_sync(client: DocragClient, args: argparse.Namespace, out: TextIO) -> int:
    """Make the index match a folder: upload files that are new or changed (by their
    SHA-256 against the server's), and with --delete remove documents this folder's
    sync put there whose file is gone. Unchanged files aren't sent at all.

    --delete only ever removes a document that carries this folder's own tag and whose
    file is no longer anywhere under the folder: a file left out by --include/--exclude
    or of a type no longer accepted is still there, and stays indexed. A folder with no
    files at all (an unmounted share), or with a folder in it that can't be read, deletes
    nothing without --force.

    ``--json``: one object on stdout, the lines on stderr."""

    directory = Path(args.directory)
    if not directory.is_dir():
        print(f"error: not a directory: {directory}", file=sys.stderr)
        return 2
    said = sys.stderr if args.json else out
    skipped: list[dict[str, str]] = []
    failed: list[dict[str, str]] = []

    def skip(path: Path, reason: str) -> None:
        skipped.append({"path": str(path), "reason": reason})
        print(f"skip  {path} ({reason})", file=said)

    tag, legacy = sync_tag(directory), legacy_sync_tag(directory)
    config = client.config()
    extensions = {ext.lower() for ext in config.get("supported_extensions", [])}
    files, _ = ingestible(
        [directory],
        extensions,
        include=args.include or (),
        exclude=args.exclude or (),
        follow_symlinks=args.follow_symlinks,
    )
    listing = client.documents()
    hashes: dict[str, str] = listing.get("content_sha256s") or {}
    indexed = set(listing.get("filenames", []))
    # Cut off part way through a write: they carry the file's hash, but not all of it.
    incomplete = set(listing.get("incomplete_filenames") or [])
    tags: dict[str, list[str]] = listing.get("tags") or {}
    code = 0
    names = document_names(files, [directory], args.keep_paths)
    if config.get("raw_documents_enabled"):
        # With originals kept the server refuses "Report.pdf" beside "report.pdf": a file
        # renamed by letter case only failed on every sync, and its changes never arrived.
        # It stays the document it is, under the name it has.
        spelled = {stored_name_key(name): name for name in indexed if tag in tags.get(name, [])}
        for path in files:
            held_as = spelled.get(stored_name_key(names[path]), names[path])
            if (
                names[path] not in indexed
                and held_as != names[path]
                and not _spelled_on_disk(directory, held_as, args.keep_paths)
            ):
                print(f"note  {path} stays indexed as {held_as}", file=said)
                names[path] = held_as
    local: dict[str, Path] = {}
    for path in files:
        first = local.setdefault(stored_name_key(names[path]), path)
        if first is not path:
            skip(path, f"another file is indexed as {names[first]}: {first}")
    changed: list[Path] = []
    adopted: list[str] = []
    kept: list[Path] = []
    sizes: dict[str, int] = listing.get("byte_sizes") or {}
    cache = HashCache()
    for path in local.values():
        try:
            # The size first: a file of another size has changed, without reading it.
            same = (
                names[path] in indexed
                and names[path] not in incomplete
                and sizes.get(names[path], path.stat().st_size) == path.stat().st_size
                and hashes.get(names[path]) == cache.sha256(path)
            )
        except OSError as exc:
            skip(path, f"cannot read it: {exc.strerror or exc}")
            continue
        held = tags.get(names[path], [])
        ours = tag in held or legacy in held
        if legacy in held and tag not in held:
            adopted.append(names[path])  # an older sync's (the name-only tag): marked ours
        if same:
            kept.append(path)
        elif names[path] in indexed and not ours and not args.adopt:
            # Indexed from somewhere else (an upload, a URL, another folder) with other
            # content: replacing it — and later deleting it — isn't this sync's call.
            skip(
                path,
                f"a different document named {names[path]} is already indexed; --adopt replaces it",
            )
            code = 1
        else:
            changed.append(path)
    cache.save()
    unchanged = len(kept)
    on_disk, unreadable = _names_on_disk(directory, args.keep_paths)
    current = {stored_name_key(names[path]): names[path] for path in kept}

    def replaced(name: str) -> bool:
        """The old spelling of a file renamed by letter case only, whose new one is
        indexed whole: until it is, the old document stays."""

        now = current.get(stored_name_key(name), name)
        return now != name and not _spelled_on_disk(directory, name, args.keep_paths)

    gone = sorted(
        name
        for name, document_tags in tags.items()
        if tag in document_tags and (stored_name_key(name) not in on_disk or replaced(name))
    )
    # Nothing readable under the folder while documents came from it: an unmounted
    # share or a wrong path looks exactly like "everything was deleted". So does a
    # folder in it that can't be read, for the documents it held.
    stand_down = bool(gone) and (not on_disk or bool(unreadable)) and not args.force
    why = (
        _SYNC_UNREADABLE.format(folders=", ".join(unreadable))
        if unreadable
        else _SYNC_STAND_DOWN.format(directory=directory)
    )
    note = {"note": why} if args.delete and stand_down else {}
    if args.dry_run:
        doomed = gone if args.delete and not stand_down else []
        for path in changed:
            print(f"send    {path}", file=said)
        for name in doomed:
            print(f"delete  {name}", file=said)
        print(
            f"{len(changed)} to send, {unchanged} unchanged"
            + (
                f", {len(gone)} to delete"
                if args.delete and not stand_down
                else f", {len(gone)} gone (--delete)"
            ),
            file=said,
        )
        if stand_down and args.delete:
            print(why, file=said)
        if args.json:
            plan = {
                "dry_run": True,
                "to_send": [str(path) for path in changed],
                "unchanged": unchanged,
                "to_delete": doomed,
                "gone": gone,
                "skipped": skipped,
                **note,
            }
            print(json.dumps(plan), file=out)
        return code
    indexed_now: list[dict[str, Any]] = []
    landed: set[Path] = set()
    if changed:
        ingest_args = argparse.Namespace(
            **{
                **vars(args),
                "paths": [str(path) for path in changed],
                "tag": [*(args.tag or []), tag],
                "include": None,
                "exclude": None,
                "background": False,
                "names": {str(path): names[path] for path in changed},
                "landed": landed,
            }
        )
        # --json: what it uploaded becomes part of this command's one object.
        report = io.StringIO()
        code = cmd_ingest(client, ingest_args, report if args.json else out) or code
        if args.json:
            uploaded = json.loads(report.getvalue() or "{}")
            indexed_now = uploaded.get("indexed", [])
            failed += uploaded.get("failed", [])
            skipped += uploaded.get("skipped", [])
    # An upload with tags replaces a document's tags: the ones it had (set by hand,
    # "hr") are put back beside this folder's, and a document taken over from an older
    # sync is marked as this folder's.
    wanted = [*(args.tag or []), tag]
    # Only what the server took: tagged as this folder's though its upload failed, the
    # document already there (--adopt) went with the next --delete.
    sent = {names[path] for path in landed}
    for name in sorted(sent | set(adopted)):
        before = tags.get(name, [])
        if name in sent:
            desired = [*before, *(t for t in wanted if t not in before)]
            if set(desired) == set(wanted):
                continue  # it had no other tags to put back
        else:
            desired = [*before, tag]
        # At most 20 tags: the sync tag is kept first, or a document with many tags
        # lost it and stopped being this folder's (never deleted, changes skipped).
        desired = [tag, *(t for t in desired if t != tag)][:20]
        try:
            client.set_tags(name, desired)
        except DocragError as exc:
            print(f"fail  tags of {name}: {exc}", file=said)
            failed.append({"filename": name, "error": f"tags: {exc}"})
            code = 1
    deleted: list[str] = []
    if args.delete and stand_down:
        print(why, file=said)
        code = 1
    for name in gone if args.delete and not stand_down else []:
        try:
            client.delete(name)
            deleted.append(name)
            print(f"deleted {name}", file=said)
        except DocragError as exc:
            print(f"fail  delete {name}: {exc}", file=said)
            failed.append({"filename": name, "error": f"delete: {exc}"})
            code = 1
    print(
        f"sync: {len(sent)} sent, {unchanged} unchanged, {len(deleted)} deleted"
        + ("" if args.delete or not gone else f", {len(gone)} gone (--delete removes them)"),
        file=said,
    )
    if args.json:
        result = {
            "sent": len(sent),
            "unchanged": unchanged,
            "deleted": deleted,
            # Still indexed though their files are gone (no --delete, or it failed).
            "gone": [name for name in gone if name not in deleted],
            "indexed": indexed_now,
            "failed": failed,
            "skipped": skipped,
            **note,
        }
        print(json.dumps(result), file=out)
    return code


_SYNC_STAND_DOWN = (
    "nothing deleted: {directory} has no files at all, which is also what an unmounted "
    "or mistyped folder looks like (--force deletes anyway)"
)


_SYNC_UNREADABLE = (
    "nothing deleted: these folders can't be read, so their documents may not be gone: "
    "{folders} (--force deletes anyway)"
)


def _finished_member(
    member: dict[str, Path],
    finished: Callable[[Path, dict[str, Any]], None],
    job_id: str,
    status: dict[str, Any],
) -> None:
    finished(member[job_id], status)


def cmd_add_url(client: DocragClient, args: argparse.Namespace, out: TextIO) -> int:
    # Refused, not ignored: a "dry run" without --sitemap added the page for real.
    if getattr(args, "dry_run", False) and (args.archive or not args.sitemap):
        print("error: --dry-run works with --sitemap only; nothing was sent", file=sys.stderr)
        return 2
    if args.archive and (args.folder or args.name):
        print("error: --archive takes no --folder or --name; nothing was sent", file=sys.stderr)
        return 2
    if args.archive:
        started = client.add_archive_url(
            args.source_url, tags=args.tag or (), keep_paths=args.keep_paths
        )
        import_id = started.get("import_id")
        if not import_id:
            print("error: the server didn't start an import (too old?)", file=sys.stderr)
            return 1
        return _follow_import(client, import_id, args, out)
    if args.sitemap:
        added = client.add_sitemap(
            args.source_url,
            tags=args.tag or (),
            refresh_minutes=args.refresh_minutes,
            max_pages=args.max_pages,
            same_host=not args.any_host,
            folder=args.folder,
            dry_run=getattr(args, "dry_run", False),
        )
        if getattr(args, "dry_run", False):
            if args.json:
                print(json.dumps(added), file=out)
                return 0
            pages = added.get("pages") or []
            for note in added.get("notes") or []:
                print(f"  {note}", file=out)
            for page in pages:
                print(f"{page.get('state'):9} {page.get('url')}", file=out)
            counts = {
                state: sum(p.get("state") == state for p in pages)
                for state in ("new", "check", "unchanged")
            }
            print(
                f"{len(pages)} page(s): {counts['new']} new, {counts['check']} to check for "
                f"changes, {counts['unchanged']} unchanged; {added.get('left_out', 0)} left out "
                "(dry run: nothing was fetched)",
                file=out,
            )
            return 0
        import_id = added.get("import_id")
        if args.wait and import_id:
            status = client.wait_for_sitemap_import(import_id, timeout=_wait_limit(args))
            # Every page fetched: neither the wait ran out nor someone cancelled it.
            finished = status.get("finished_at") is not None and status.get("state") != "cancelled"
            code = 0 if finished and not status.get("failed") else 1
            if args.json:
                print(json.dumps(status), file=out)
                return code
            for problem in status.get("problems", []):
                print(f"  {problem}", file=out)
            print(
                f"{status.get('queued', 0)} queued, {status.get('unchanged', 0)} unchanged, "
                f"{status.get('failed', 0)} failed, {status.get('skipped', 0)} skipped "
                f"of {status.get('total', 0)} page(s)"
                f"{'' if status.get('finished_at') is not None else ' so far (still going)'}",
                file=out,
            )
            return code
        if args.json:
            print(json.dumps(added), file=out)
            return 0
        for url in added.get("urls", []):
            print(f"queue {url}", file=out)
        for note in added.get("notes") or []:
            print(f"  {note}", file=out)
        print(
            f"{len(added.get('urls', []))} page(s) being added in the background "
            f"({added.get('left_out', 0)} left out); `docrag jobs` shows them",
            file=out,
        )
        return 0
    job = client.upload_url(
        args.source_url,
        args.name,
        tags=args.tag or (),
        refresh_minutes=args.refresh_minutes,
        replace=args.replace,
        folder=args.folder,
    )
    status = client.wait_for_jobs([job["job_id"]], timeout=_wait_limit(args))[job["job_id"]]
    succeeded = status.get("state") == "done"
    if args.json:
        print(
            json.dumps(status if succeeded else {**status, "error": _job_error(status)}), file=out
        )
    elif succeeded:
        print(f"ok    {args.source_url} → {status.get('filename')}", file=out)
    else:
        print(f"fail  {args.source_url}: {_job_error(status)}", file=out)
    return 0 if succeeded else 1


def cmd_read(client: DocragClient, args: argparse.Namespace, out: TextIO) -> int:
    """A document's indexed passages: around a cited chunk, or from passage --start."""

    if args.around:
        page = client.content(args.file, around=args.around, radius=args.radius)
    else:
        start = max(1, args.start)
        page = client.content(args.file, start=start, end=start + max(1, args.count) - 1)
    if args.json:
        print(json.dumps(page), file=out)
        return 0
    if args.around and not page.get("target_found", True):
        print(f"(no passage {args.around} in {args.file}; showing its start)", file=sys.stderr)
    for chunk in page.get("chunks", []):
        page_no, end = chunk.get("page"), chunk.get("page_end")
        pages = f"p.{page_no}-{end}" if end else f"p.{page_no}"
        print(
            f"[{chunk.get('chunk_ordinal')}] {pages} · {chunk.get('section') or '-'} "
            f"({chunk.get('chunk_id')})\n{chunk.get('text', '')}\n",
            file=out,
        )
    print(f"({page.get('total_chunks')} passages in all)", file=out)
    return 0


def cmd_delete(client: DocragClient, args: argparse.Namespace, out: TextIO) -> int:
    """Delete each file named; one that fails doesn't stop the rest (exit 1 if any did)."""

    deleted: list[str] = []
    failed: list[dict[str, Any]] = []
    for name in args.files:
        try:
            client.delete(name)
        except DocragError as exc:
            failed.append({"filename": name, "error": str(exc), "status": exc.status_code})
            if not args.json:
                code = f" ({exc.status_code})" if exc.status_code else ""
                print(f"error{code}: {name}: {exc}", file=sys.stderr)
            continue
        deleted.append(name)
        if not args.json:
            print(f"deleted {name}", file=out)
    if args.json:
        print(json.dumps({"deleted": deleted, "failed": failed}), file=out)
    return 1 if failed else 0


def cmd_tags(client: DocragClient, args: argparse.Namespace, out: TextIO) -> int:
    """``set`` replaces a document's tags; ``add``/``remove`` change the current ones."""

    if args.action == "set":
        wanted = list(args.tags)
    else:
        current = list(client.documents().get("tags", {}).get(args.file, []))
        if args.action == "add":
            wanted = current + [tag for tag in args.tags if tag not in current]
        else:
            drop = {tag.casefold() for tag in args.tags}
            wanted = [tag for tag in current if tag.casefold() not in drop]
    stored = client.set_tags(args.file, wanted)
    if args.json:
        print(json.dumps({"filename": args.file, "tags": stored}), file=out)
    else:
        print(f"{args.file}: {', '.join(stored) or '(no tags)'}", file=out)
    return 0


def _follow(
    client: DocragClient, jobs: list[dict[str, Any]], args: argparse.Namespace, out: TextIO
) -> int:
    """Wait for ``jobs`` and print each outcome; 1 when any failed or wasn't followed."""

    if not jobs:
        if args.json:
            print("[]", file=out)
        return 0
    names = {job["job_id"]: job.get("filename") for job in jobs}
    statuses = client.wait_for_jobs(list(names), timeout=_wait_limit(args))
    failed = 0
    for job_id, status in statuses.items():
        ok = status.get("state") == "done"
        failed += not ok
        if not args.json:
            note = " (unchanged)" if status.get("unchanged") else ""
            detail = "" if ok else f": {_job_error(status)}"
            label = "ok   " if ok else "fail "
            print(f"{label} {status.get('filename') or names[job_id]}{note}{detail}", file=out)
    if args.json:
        print(json.dumps(list(statuses.values())), file=out)
    return 1 if failed else 0


def cmd_reindex(client: DocragClient, args: argparse.Namespace, out: TextIO) -> int:
    if bool(args.stale) == bool(args.file):
        print("error: name a document, or pass --stale (not both)", file=sys.stderr)
        return 2
    if args.stale:
        report = client.reindex_stale()
        jobs, deferred = report.get("jobs", []), report.get("deferred", [])
        busy, failed = report.get("in_progress", []), report.get("failed", [])
        no_original = report.get("no_original", [])
        outdated = report.get("originals_outdated", [])
        # Beside --json's one value on stdout, not lost.
        notes = sys.stderr if args.json else out
        print(f"{len(jobs)} queued, {len(deferred)} deferred (queue full)", file=notes)
        if busy:
            print(f"already being indexed: {', '.join(busy)}", file=notes)
        if failed:
            print(f"could not be queued: {', '.join(failed)}", file=notes)
        if no_original:
            print(
                f"no original kept, upload again to re-index: {', '.join(no_original)}",
                file=notes,
            )
        if outdated:
            print(
                "the original kept is an older version, upload the current file again: "
                f"{', '.join(outdated)}",
                file=notes,
            )
        left = deferred or failed or no_original or outdated
        return _follow(client, jobs, args, out) or (1 if left else 0)
    return _follow(client, [client.reindex(args.file)], args, out)


def cmd_rename(client: DocragClient, args: argparse.Namespace, out: TextIO) -> int:
    return _follow(client, [client.rename(args.file, args.new_name)], args, out)


def cmd_refresh(client: DocragClient, args: argparse.Namespace, out: TextIO) -> int:
    if args.every is not _NOT_GIVEN:
        result = client.set_refresh_interval(args.file, args.every)
        if args.json:
            print(json.dumps(result), file=out)
        else:
            minutes = result.get("refresh_minutes")
            said = (
                "the server's interval"
                if minutes is None
                else "never"
                if minutes == 0
                else f"every {minutes} min"
            )
            print(f"{args.file}: checked {said}", file=out)
        return 0
    result = client.refresh(args.file, accept_redirect=args.accept_redirect)
    if result.get("unchanged") and "job_id" not in result:
        if args.json:
            print(json.dumps(result), file=out)
        else:
            print(f"{args.file}: unchanged at its source", file=out)
        return 0
    return _follow(client, [result], args, out)


def cmd_versions(client: DocragClient, args: argparse.Namespace, out: TextIO) -> int:
    if args.restore:
        return _follow(client, [client.restore_version(args.file, args.restore)], args, out)
    versions = client.versions(args.file)
    if args.json:
        print(json.dumps(versions), file=out)
    elif not versions:
        print(f"no earlier versions of {args.file} (RAW_DOCUMENT_VERSIONS)", file=out)
    for version in versions if not args.json else []:
        print(f"{version['version']}  {version['size']} bytes", file=out)
    return 0


def cmd_preview(client: DocragClient, args: argparse.Namespace, out: TextIO) -> int:
    path = Path(args.file)
    preview = client.preview(path)
    if args.json:
        print(json.dumps(preview), file=out)
        return 0
    print(
        f"{preview['filename']}: {preview['chunk_count']} passages in "
        f"{preview['section_count']} sections, {preview['page_count']} page(s)",
        file=out,
    )
    for chunk in preview.get("first_chunks", [])[: args.count]:
        text = " ".join(str(chunk.get("text", "")).split())
        print(
            f"\n#{chunk.get('ordinal')} p.{chunk.get('page')} · {chunk.get('section')}\n"
            f"   {text[:240]}",
            file=out,
        )
    return 0


def cmd_jobs(client: DocragClient, args: argparse.Namespace, out: TextIO) -> int:
    if args.retry:
        return _follow(client, [client.retry_job(args.retry)], args, out)
    if args.cancel:
        status = client.cancel_job(args.cancel)
        if args.json:
            print(json.dumps(status), file=out)
        else:
            print(f"cancel requested: {status.get('filename')} ({status.get('state')})", file=out)
        return 0
    if args.recent or args.failed:
        jobs = client.finished_jobs(failed_only=args.failed, limit=args.limit)
    else:
        jobs = client.active_jobs()
    if args.json:
        print(json.dumps(jobs), file=out)
        return 0
    if not jobs:
        print(
            "no failed jobs kept"
            if args.failed
            else "no finished jobs kept"
            if args.recent
            else "no indexing jobs running",
            file=out,
        )
    for job in jobs:
        progress = (
            f" {job.get('chunks_done')}/{job.get('chunks_total')}"
            if job.get("chunks_total") and job.get("state") not in ("done", "failed")
            else ""
        )
        line = f"{job.get('job_id')}  {job.get('state')}{progress}  {job.get('filename')}"
        if job.get("error"):
            line += f"\n    {job['error']}"
            if job.get("retryable"):
                line += f"\n    retry: docrag jobs --retry {job.get('job_id')}"
        print(line, file=out)
    return 0


def cmd_original(client: DocragClient, args: argparse.Namespace, out: TextIO) -> int:
    destination = Path(args.output or Path(args.file).name)
    written = client.original(args.file, destination)
    print(f"wrote {written} bytes to {destination}", file=sys.stderr)
    if args.json:
        print(json.dumps({"output": str(destination), "bytes": written}), file=out)
    return 0


def cmd_workspaces(client: DocragClient, args: argparse.Namespace, out: TextIO) -> int:
    if args.action == "list":
        listing = client.workspaces()
        if args.json:
            print(json.dumps(listing), file=out)
        elif not listing.get("enabled"):
            print("workspaces are not enabled on this server (WORKSPACES_ENABLED)", file=out)
        else:
            for name in ["(default)", *listing.get("workspaces", [])]:
                print(name, file=out)
        return 0
    if not args.name:
        print(f"error: workspaces {args.action} needs a name", file=sys.stderr)
        return 2
    if args.action == "create":
        client.create_workspace(args.name)
    else:
        client.delete_workspace(args.name)
    if args.json:
        print(json.dumps({args.action: args.name}), file=out)
    else:
        print(f"{args.action}d workspace {args.name}", file=out)
    return 0


def cmd_watch(client: DocragClient, args: argparse.Namespace, out: TextIO) -> int:
    allow = args.allow_deletions
    # Read first: the pass may be over before it could be asked what it had held.
    held = _held_deletions(client.watch_status()) if allow is not None else []
    if allow is not None:
        client.watch_scan(allow_deletions=True, workspace=allow or None)
    elif args.scan:
        client.watch_scan()
    status = client.watch_status()
    if args.json:
        print(json.dumps(status), file=out)
        return 0
    print(f"watching {status.get('folder')}: {status.get('files', 0)} files", file=out)
    if allow is not None:
        names = [name for folder, name in held if allow in ("", folder)]
        said = f"deleting: {', '.join(names)}" if names else "no deletions were held"
        print(f"(a pass was started; {said})", file=out)
        return 0
    if args.scan:
        print("(a pass was started; run again to see its result)", file=out)
    for retry in status.get("retrying", []):
        print(
            f"retry   {retry.get('filename')} (attempt {retry.get('attempts')}): "
            f"{retry.get('error')}",
            file=out,
        )
    for name in status.get("gave_up", []):
        print(f"gave up {name} (tried again when it changes)", file=out)
    for problem in status.get("problems", []):
        print(f"skip    {problem}", file=out)
    folders = status.get("folders") or [status]
    for folder in folders:
        names = folder.get("held_deletions", [])
        for name in names:
            print(f"held    {name} (its file is gone; the document is kept)", file=out)
        if names:
            option = f" {folder['workspace']}" if len(folders) > 1 else ""
            print(
                f"        {folder.get('held_reason')}. If they were deleted on purpose: "
                f"docrag watch --allow-deletions{option}",
                file=out,
            )
    return 0


def _held_deletions(status: dict[str, Any]) -> list[tuple[str, str]]:
    """(workspace, name) of each document a watched folder keeps though its file is gone."""

    return [
        (str(folder.get("workspace", "default")), str(name))
        for folder in status.get("folders") or [status]
        for name in folder.get("held_deletions", [])
    ]


def cmd_outline(client: DocragClient, args: argparse.Namespace, out: TextIO) -> int:
    outline = client.outline(args.filename)
    if args.json:
        print(json.dumps(outline), file=out)
        return 0
    for entry in outline.get("sections", []):
        print(f"p. {entry.get('page'):>4}  {entry.get('section')}", file=out)
    if outline.get("truncated"):
        print("(more sections than the outline lists)", file=out)
    return 0


# In the order they are looked for: ">=" before ">", "!=" before "=".
_WHERE_TESTS = {
    ">=": "greater_or_equal",
    "<=": "less_or_equal",
    "!=": "not_equals",
    ">": "greater",
    "<": "less",
    "=": "equals",
    "~": "contains",
}
_WHERE_RE = re.compile(r"(?P<column>.+?)\s*(?P<test>>=|<=|!=|>|<|=|~)\s*(?P<value>.+)", re.DOTALL)


def calculation_filters(conditions: Sequence[str]) -> list[dict[str, str]]:
    """``Region=North`` and the like as a calculation's filters; ValueError on another."""

    filters = []
    for condition in conditions:
        read = _WHERE_RE.fullmatch(condition.strip())
        if read is None:
            raise ValueError(f"expected COLUMN=VALUE (or !=, <, <=, >, >=, ~), got {condition!r}")
        test = _WHERE_TESTS[read["test"]]
        filters.append({"column": read["column"], "test": test, "value": read["value"]})
    return filters


def calculation_request(
    operation: str,
    column: str | None,
    *,
    where: Sequence[str] = (),
    by: str | None = None,
    per: str | None = None,
    sheet: str | None = None,
    top: int | None = None,
    bottom: int | None = None,
    nth: bool = False,
    share: bool = False,
    of: Sequence[str] = (),
    difference: Sequence[str] | None = None,
) -> dict[str, Any]:
    """The body of a calculation; ValueError says what doesn't go together."""

    if column is None and operation != "count":
        raise ValueError(f"name the column to take the {operation} of")
    if per is not None and by is None:
        raise ValueError(f"--per {per} needs --by and a column of dates")
    if nth and top is None and bottom is None:
        raise ValueError("--nth needs --top or --bottom, which say which place")
    if difference and by is None:
        raise ValueError("--difference needs --by, the column the two values are in")
    whole = calculation_filters(of)
    request = {
        "operation": operation,
        "column": column,
        "sheet": sheet,
        "filters": [*whole, *calculation_filters(where)],
        "group_by": by,
        "group_by_period": per,
        "top": top,
        "bottom": bottom,
        # Left out when unused: a server from before these fields takes the rest.
        "nth": nth or None,
        "share_of": whole if share or whole else None,
        "difference": list(difference) if difference else None,
    }
    return {name: value for name, value in request.items() if value is not None}


def cmd_calculate(client: DocragClient, args: argparse.Namespace, out: TextIO) -> int:
    try:
        query = calculation_request(
            args.operation,
            args.column,
            where=args.where or [],
            by=args.by,
            per=args.per,
            sheet=args.sheet,
            top=args.top,
            bottom=args.bottom,
            nth=args.nth,
            share=args.share,
            of=args.of or [],
            difference=args.difference,
        )
    except ValueError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    result = client.calculate(args.filename, query)
    if args.json:
        print(json.dumps(result), file=out)
        return 0
    for line in calculation_lines(result, args.per):
        print(line, file=out)
    return 0


def calculation_lines(result: dict[str, Any], per: str | None = None) -> list[str]:
    """A calculation's answer as lines: each group, the figure, the rows it came from."""

    groups = result.get("groups", [])
    query = result.get("query") or {}
    compared = query.get("difference") is not None
    placed = query.get("top") is not None or query.get("bottom") is not None
    if per is not None and not placed and not compared:
        # "2026-03", "2026-Q1": in the order of time, not the largest first.
        groups = sorted(groups, key=lambda group: str(group.get("group")).replace("(", "~"))
    lines = [
        f"{group.get('group')}: {group.get('value') or 'no numbers'}"
        + (f" ({group['amount']})" if group.get("amount") else "")
        for group in groups
    ]
    value = result.get("value") or "no numbers"
    if compared:
        lines.append(f"Difference: {value}")
    elif placed and groups:
        # One group says its own figure, and averages don't add up.
        if len(groups) > 1 and query.get("operation") in ("sum", "count"):
            lines.append(f"Together: {value}")
    else:
        lines.append(f"All together: {value}" if groups else value)
    if result.get("tied"):
        lines.append(f"{result['tied']} more with the same value as the last")
    used, skipped = result.get("rows_used", 0), result.get("rows_skipped", 0)
    said = f"from {used} row(s)"
    if result.get("rows"):
        said += f" ({result['rows']})"
    if skipped:
        counted = str((result.get("query") or {}).get("operation")).startswith("count")
        said += f"; {skipped} without a {'value' if counted else 'number'} skipped"
    if result.get("total_rows"):
        said += f"; {result['total_rows']} total row(s) left out"
    lines.append(said)
    lines.extend(f"  {row}" for row in result.get("held_by", []))
    lines.extend(f"note: {note}" for note in result.get("notes", []))
    return lines


def cmd_shares(client: DocragClient, args: argparse.Namespace, out: TextIO) -> int:
    """Shared answers: list them, print one, or delete one."""

    if args.action != "list" and not args.share_id:
        what = "a saved answer (a file, or -)" if args.action == "create" else "a share id"
        print(f"error: shares {args.action} needs {what}", file=sys.stderr)
        return 2
    if args.action == "create":
        return _create_share(client, args, out)
    if args.action == "delete":
        client.delete_share(args.share_id)
        said = json.dumps({"deleted": args.share_id}) if args.json else f"deleted {args.share_id}"
        print(said, file=out)
        return 0
    if args.action == "show":
        share = client.read_share(args.share_id)
        if args.json:
            print(json.dumps(share), file=out)
            return 0
        print(f"{share.get('title')} (shared by {share.get('created_by')})", file=out)
        for turn in share.get("conversation") or []:
            print(f"\nQ: {turn.get('question')}\nA: {turn.get('answer')}", file=out)
            for source in turn.get("sources") or []:
                print(
                    f"  [{source.get('source_number')}] {source.get('filename')} "
                    f"p.{source.get('page')}{calculated_text(source)}",
                    file=out,
                )
        return 0
    shares = client.shares(mine=args.mine)
    if args.json:
        print(json.dumps(shares), file=out)
        return 0
    if not shares:
        print("no shared answers in this workspace", file=out)
    for share in shares:
        print(
            f"{share.get('id')}  {share.get('turns')} answer(s)  by "
            f"{share.get('created_by')}  {share.get('title')}",
            file=out,
        )
    return 0


def _create_share(client: DocragClient, args: argparse.Namespace, out: TextIO) -> int:
    """``shares create PATH``: a share of a saved ``ask --json`` answer; 2 for a file
    that isn't one, or when the question is known neither from it nor --question."""

    try:
        path = args.share_id
        text = sys.stdin.read() if path == "-" else Path(path).read_text("utf-8")
        saved = json.loads(text)
    except (OSError, UnicodeDecodeError, ValueError) as exc:
        print(f"error: {args.share_id}: {exc}", file=sys.stderr)
        return 2
    if not isinstance(saved, dict) or not isinstance(saved.get("answer"), str):
        print(f'error: {args.share_id}: it has no "answer"', file=sys.stderr)
        return 2
    question = args.question or saved.get("question")
    if not isinstance(question, str) or not question.strip():
        print("error: the saved answer doesn't say its question; pass --question", file=sys.stderr)
        return 2
    turn = {
        "question": question,
        "answer": saved["answer"],
        "sources": [s for s in saved.get("sources") or [] if isinstance(s, dict)],
        "answer_status": saved.get("answer_status"),
        "model": saved.get("model"),
        "truncated": bool(saved.get("truncated", False)),
    }
    title = (args.title or question).strip()[:200]
    share = client.create_share(title, [turn])
    if args.json:
        print(json.dumps(share), file=out)
    else:
        print(f"shared as {share.get('id')}", file=out)
    return 0


def cmd_access(client: DocragClient, args: argparse.Namespace, out: TextIO) -> int:
    """What this key unlocks: ``full``, ``read`` (asking and reading only) or ``open``
    (no key configured), its name, and the workspaces it may use."""

    access = client.access()
    if args.json:
        print(json.dumps(access), file=out)
        return 0
    spaces = access.get("workspaces")
    print(f"access: {access.get('access')}", file=out)
    if access.get("key_name"):
        print(f"key: {access.get('key_name')}", file=out)
    print(f"workspaces: {', '.join(spaces) if spaces else 'all'}", file=out)
    return 0


def cmd_dedupe(client: DocragClient, args: argparse.Namespace, out: TextIO) -> int:
    """The listing's same-bytes groups; ``--delete`` keeps each group's first name (the
    server puts the copy with the most tags, or a source URL, first) and deletes the
    other copies. One that can't be deleted (gone already, or busy) is reported and the
    rest go on. Exit 1 when copies remain."""

    groups = [list(group["filenames"]) for group in client.duplicates().get("groups", [])]
    deleted: list[str] = []
    failed: dict[str, str] = {}
    merged: dict[str, list[str]] = {}
    if args.delete and getattr(args, "merge", False):
        tags = client.documents().get("tags", {})
        for group in groups:
            kept, *copies = group
            union = list(dict.fromkeys(t for name in group for t in tags.get(name, [])))
            if union != list(tags.get(kept, [])):
                try:
                    merged[kept] = client.set_tags(kept, union)
                except DocragError as exc:
                    # Its copies keep the tags, then: none is deleted.
                    for name in copies:
                        failed[name] = f"not deleted: its tags couldn't be merged ({exc})"
    if args.delete:
        for group in groups:
            for name in group[1:]:
                if name in failed:
                    continue
                try:
                    client.delete(name)
                except DocragError as exc:
                    failed[name] = str(exc)
                    continue
                deleted.append(name)
    if args.json:
        print(
            json.dumps(
                {"duplicate_groups": groups, "deleted": deleted, "failed": failed, "merged": merged}
            ),
            file=out,
        )
    else:
        for group in groups:
            kept, *copies = group
            verb = "deleted" if args.delete else "copies"
            print(f"keep {kept}; {verb}: {', '.join(copies)}", file=out)
        print(
            f"{len(groups)} group(s) of identical documents"
            + (f"; {len(deleted)} copies deleted" if args.delete else ""),
            file=out,
        )
        for name, tags_now in merged.items():
            print(f"tags of {name}: {', '.join(tags_now)}", file=out)
        for name, reason in failed.items():
            print(f"could not delete {name}: {reason}", file=out)
    return 0 if (args.delete and not failed) or not groups else 1


def cmd_metrics(client: DocragClient, args: argparse.Namespace, out: TextIO) -> int:
    """The server's Prometheus metrics (``GET /metrics``; needs the full key); with
    ``--grep``, only the lines that contain it."""

    text = client.metrics()
    lines = [line for line in text.splitlines() if not args.grep or args.grep in line]
    if args.json:
        print(json.dumps({"metrics": "\n".join(lines)}), file=out)
        return 0
    for line in lines:
        print(line, file=out)
    return 0


def _extraction_fields(specs: Sequence[str]) -> list[dict[str, str]]:
    fields: list[dict[str, str]] = []
    for spec in specs:
        name, _, description = spec.partition("=")
        fields.append({"name": name.strip(), "description": description.strip()})
    return fields


# A row whose reply stopped at the token limit (``truncated``): later fields are missing.
_CUT_OFF = "the model's reply was cut off; fields after the cut may be missing"
# A row whose prompt the model server cut (``prompt_cut``).
_PROMPT_CUT = "the model read only part of the prompt (raise OLLAMA_NUM_CTX); fields may be missing"
# Polls of an extraction that may fail in a row (a restart, a rate limit) before giving up.
EXTRACT_POLL_ATTEMPTS = 4
_EXTRACT_RETRY_STATUSES = (None, 429, 502, 503, 504)


def _row_notes(row: dict[str, Any]) -> list[str]:
    notes = [str(row["incomplete"])] if row.get("incomplete") else []
    return notes + [
        note for key, note in (("truncated", _CUT_OFF), ("prompt_cut", _PROMPT_CUT)) if row.get(key)
    ]


# A plain negative amount or percentage: a spreadsheet reads it as itself.
_PLAIN_NUMBER_RE = re.compile(r"-\d[\d.,]*\s?%?")


def _harmless(text: str) -> str:
    """``text`` with a leading ' where a spreadsheet would run it as a formula: a
    document can say "=HYPERLINK(…)" (as the UI's ``csvCell``)."""

    if text.startswith(("=", "+", "-", "@", "\t", "\r")) and not _PLAIN_NUMBER_RE.fullmatch(text):
        return f"'{text}"
    return text


def _extracted_value(value: dict[str, Any]) -> str:
    if value.get("status") in (None, "not_found", "not_read"):
        return ""
    return _harmless(str(value.get("value") or ""))


def _extracted_pages(value: dict[str, Any]) -> str:
    if value.get("status") == "unsupported":
        return "no source cited"
    pages = "; ".join(f"p. {source['page']}" for source in value.get("sources") or [])
    return f"{pages} doesn't state it" if value.get("status") == "not_in_source" else pages


def follow_extraction(
    client: DocragClient, extraction_id: str, poll: float, *, sleep: Any = time.sleep
) -> dict[str, Any]:
    """An extraction read until it ends; the job. A passing error is retried. Left
    early (Ctrl-C, an error that stays), the job is cancelled: it would go on spending
    model calls on the documents left, with nobody reading them. The rows read by then
    come back as a job in the state "stopped", its ``error`` saying why; with none, the
    error is raised."""

    failures = 0
    job: dict[str, Any] = {}
    try:
        while True:
            try:
                job = client.extraction(extraction_id)
            except DocragError as exc:
                failures += 1
                if (
                    exc.status_code not in _EXTRACT_RETRY_STATUSES
                    or failures >= EXTRACT_POLL_ATTEMPTS
                ):
                    raise
                sleep(poll * failures)
                continue
            failures = 0
            if job.get("state") in ("done", "cancelled", "failed"):
                return job
            sleep(poll)
    except BaseException as exc:
        # Best effort: the first error is the one to report.
        with contextlib.suppress(Exception):
            job = client.cancel_extraction(extraction_id)
        if not job.get("rows") or not isinstance(exc, DocragError | KeyboardInterrupt):
            raise
        interrupted = isinstance(exc, KeyboardInterrupt)
        return {
            **job,
            "state": "stopped",
            "error": "interrupted" if interrupted else str(exc),
            "interrupted": interrupted,
        }


def cmd_extract(client: DocragClient, args: argparse.Namespace, out: TextIO) -> int:
    """Named fields read out of each document (EXTRACTION_ENABLED), followed until done,
    then written as CSV (a document per row, a field per column, then each value's
    pages) or as the server's JSON. Exit 1 when a document couldn't be read."""

    import csv

    keep_as = getattr(args, "keep_as", None)
    if keep_as:
        client.registers()  # off, or not there: said before a model call is spent
    started = client.start_extraction(_extraction_fields(args.field), list(args.doc))
    job = follow_extraction(client, str(started["extraction_id"]), args.poll)
    if getattr(args, "json", False) or args.format == "json":
        out.write(json.dumps(job, indent=2) + "\n")
    else:
        fields = [str(name) for name in job.get("fields", [])]
        writer = csv.writer(out, lineterminator="\n")
        writer.writerow(["document", *fields, *(f"{name} (source)" for name in fields), "error"])
        for row in job.get("rows", []):
            values = {value["field"]: value for value in row.get("values") or []}

            writer.writerow(
                [
                    _harmless(str(row["filename"])),
                    *(_extracted_value(values.get(name, {})) for name in fields),
                    *(_extracted_pages(values.get(name, {})) for name in fields),
                    row.get("error") or "; ".join(_row_notes(row)),
                ]
            )
    for note in (_CUT_OFF, _PROMPT_CUT):
        cut = [str(row["filename"]) for row in job.get("rows", []) if note in _row_notes(row)]
        if cut:
            print(f"{note}: {', '.join(cut)}", file=sys.stderr)
    if keep_as and job.get("state") != "done":
        print(f"not kept as {keep_as}: the extraction didn't finish", file=sys.stderr)
    if job.get("state") == "stopped":
        print(
            f"Stopped with {job.get('done', 0)} of {job.get('total', 0)} documents read: "
            f"{job.get('error')}",
            file=sys.stderr,
        )
        return 130 if job.get("interrupted") else 1  # the shell's code for Ctrl-C
    if job.get("state") == "failed":
        print(f"The extraction failed: {job.get('error')}", file=sys.stderr)
        return 1
    if job.get("state") == "cancelled":
        print("The extraction was cancelled; its rows are not complete.", file=sys.stderr)
        return 1
    if keep_as:
        kept = client.create_register(
            keep_as, str(started["extraction_id"]), args.keep_tag, args.keep_all
        )
        print(f"kept as the register {kept['id']} ({kept['name']})", file=sys.stderr)
    return 1 if any(row.get("error") for row in job.get("rows", [])) else 0
