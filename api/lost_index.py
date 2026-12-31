"""Workspaces whose index is gone while their originals are kept: a wiped Qdrant volume,
a collection deleted by hand.

The default workspace's collection is made again, empty, on first use; any other's is
not (``WorkspaceGoneError``), so a wiped Qdrant took those off the list of workspaces and
nothing said that their originals were still there. Finding one only reads: its
collection comes back when a rebuild is asked for (POST /admin/rebuild naming it, or
AUTO_REBUILD_LOST_INDEX), never by being looked at."""

from __future__ import annotations

import os
from collections.abc import Sequence
from dataclasses import dataclass
from weakref import WeakKeyDictionary

from qdrant_client import QdrantClient

from api import imports
from api.raw_documents import RawDocumentStore, stored_names_in
from api.rebuild import originals_to_rebuild
from api.repository import VectorRepository
from api.settings import AppSettings
from api.workspaces import (
    RESERVED_NAMES,
    WorkspaceError,
    list_workspaces,
    settings_for,
    validate_name,
    workspace_of,
)


@dataclass(frozen=True)
class LostIndex:
    """One workspace with stored originals and no indexed document."""

    settings: AppSettings
    originals: list[str]
    # Its collection doesn't exist: a rebuild has to be told to make it.
    missing: bool = False

    @property
    def label(self) -> str:
        return workspace_of(self.settings) or "default"


def _folders(settings: AppSettings) -> list[str]:
    """The workspaces with a folder of originals, whether or not anything is in it."""

    try:
        entries = sorted(os.listdir(os.path.join(settings.raw_document_dir or "", "workspaces")))
    except OSError:
        return []
    names = []
    for entry in entries:
        try:
            # Not "default": one made before the name was reserved can't be named to a
            # rebuild (every client means the default workspace by it).
            if validate_name(entry) == entry and entry not in RESERVED_NAMES:
                names.append(entry)
        except WorkspaceError:
            continue
    return names


def missing_originals(settings: AppSettings, name: str) -> list[str]:
    """The originals kept for workspace ``name``, read without making its folder."""

    directory = settings_for(settings, name).raw_document_dir
    return sorted(stored_names_in(directory)) if directory else []


def lost_workspaces(client: QdrantClient, settings: AppSettings) -> list[str]:
    """Workspaces that still have originals under RAW_DOCUMENT_DIR but no collection."""

    if not settings.raw_document_dir or not settings.workspaces_enabled:
        return []
    # The folders first: a workspace made and filled between the two reads would
    # otherwise have originals and not be on the older list.
    folders = _folders(settings)
    if not folders or imports.migrating():
        return []  # none kept; or a server bundle is making its workspaces
    existing = set(list_workspaces(client, settings.qdrant_collection))
    return [name for name in folders if name not in existing and missing_originals(settings, name)]


def emptied_index(
    repository: VectorRepository, settings: AppSettings, store: RawDocumentStore | None
) -> LostIndex | None:
    """``settings``' workspace when its collection holds no document while originals are
    kept; None too while an import is filling it."""

    if store is None or not store.stored_names() or repository.filename_metadata(settings):
        return None
    if imports.importing_into(str(settings.qdrant_collection)):
        return None  # a rebuild or restore is filling it
    names = originals_to_rebuild(repository, settings, store)
    return LostIndex(settings, names) if names else None


# What the last check found, for readiness: per client, so nothing outlives a server.
_found: WeakKeyDictionary[QdrantClient, tuple[str, ...]] = WeakKeyDictionary()


def remember(client: QdrantClient, labels: Sequence[str]) -> None:
    _found[client] = tuple(labels)


def still_lost(client: QdrantClient, settings: AppSettings) -> list[str]:
    """The workspaces the last check found, less those that hold something again. Asks
    Qdrant only when there were any (readiness is polled every few seconds)."""

    lost = []
    for label in _found.get(client, ()):
        name = "" if label == "default" else label
        collection = settings_for(settings, name).qdrant_collection
        try:
            filled = client.count(collection_name=collection, exact=False).count > 0
        except Exception:  # noqa: BLE001 - no such collection: still lost
            filled = False
        if not filled:
            lost.append(label)
    return lost
