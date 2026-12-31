"""What a workspace has besides its documents: its word list and its own settings, as a
backup and a migration bundle carry them."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Any

from pydantic import ValidationError

from api.glossary import clean_entries, glossary_store
from api.schemas import WorkspaceSettingsRequest
from api.settings import AppSettings
from api.workspace_settings import WORKSPACE_SETTING_FIELDS, WorkspaceSettingsStore


@dataclass
class PutBack:
    """What ``put_back`` restored, and why it left something out."""

    settings: bool = False
    glossary: int = 0
    notes: list[str] = field(default_factory=list)


def put_back(
    *,
    values: object,
    glossary: object,
    settings: AppSettings,
    own_settings: WorkspaceSettingsStore,
    name: str,
) -> PutBack:
    """A workspace's settings and word list out of a backup or bundle, each only when it
    has none here: as with its documents, what is here already is never overwritten."""

    done = PutBack()
    if isinstance(values, Mapping) and values:
        kept: dict[str, Any] = {k: v for k, v in values.items() if k in WORKSPACE_SETTING_FIELDS}
        try:
            # Checked as PUT /workspaces/{name}/settings checks them: a wrong type
            # stored here broke every question in the workspace.
            checked = WorkspaceSettingsRequest(**kept).model_dump(exclude_none=True)
        except ValidationError:
            checked = {}
            done.notes.append("its settings were not valid here; left at the defaults")
        if checked and own_settings.get(name):
            done.notes.append("kept the settings it already has here")
        elif checked:
            own_settings.put(name, checked)
            done.settings = True
    if isinstance(glossary, list) and glossary:
        store = glossary_store(settings)
        if store.get(name):
            done.notes.append("kept the word list it already has here")
            return done
        try:
            entries = clean_entries((str(term), str(meaning)) for term, meaning in glossary)
            store.put(name, entries)
            done.glossary = len(entries)
        except (TypeError, ValueError):
            done.notes.append("its word list was not valid here; left out")
    return done
