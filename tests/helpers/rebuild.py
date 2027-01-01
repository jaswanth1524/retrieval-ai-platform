"""Stand-ins for what a rebuild from the originals reads."""

from __future__ import annotations

from typing import Any

from api.imports import BackgroundImport


def rebuild_status() -> BackgroundImport:
    return BackgroundImport(
        id="i", kind="rebuild", name="rebuild", workspace="", collection="c", started_at=0.0
    )


class StoredOriginals:
    def __init__(self, files: dict[str, bytes | None], sizes: dict[str, int | None]) -> None:
        self.files, self.sizes = files, sizes

    def size(self, name: str) -> int | None:
        return self.sizes.get(name)

    def read(self, name: str) -> bytes | None:
        return self.files.get(name)

    def details(self, name: str) -> dict[str, object]:
        return {"tags": ["Finance"], "uploaded_at": 5.0}


class IndexedNames:
    def __init__(self, indexed: set[str] | None = None) -> None:
        self.indexed = indexed or set()

    def content_identity(self, settings: Any, name: str) -> str | None:
        return "id" if name in self.indexed else None
