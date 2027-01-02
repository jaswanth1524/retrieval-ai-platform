"""Registers in a backup, and so in a migration bundle, which holds one of each workspace:
``registers.jsonl``, a line for each register followed by one for each of its rows.

With the rows nothing is read, or paid for, again: a restored document holds the same
bytes, so what was read from it still stands.
"""

from __future__ import annotations

import io
import itertools
import json
import logging
import zipfile
from collections.abc import Iterator
from dataclasses import dataclass
from typing import IO, Annotated

from pydantic import BaseModel, Field, StringConstraints, ValidationError

from api.extraction_types import ExtractionField
from api.registers import (
    MAX_REGISTERS_PER_WORKSPACE,
    Register,
    RegisterLimitError,
    RegisterStore,
    StoredRow,
)
from api.schemas.extraction import ExtractionFieldRequest, RegisterName
from api.schemas.limits import RequestFilename, RequestTag
from api.whole_text import loads_whole, whole_text

logger = logging.getLogger(__name__)

MEMBER = "registers.jsonl"
# Twenty fields with their passages' quotes are some tens of KB; a longer line is junk.
_LINE_MAX_CHARS = 1024 * 1024
# What a restore reads of it, whoever wrote the backup.
_MAX_CHARS = 512 * 1024 * 1024

_Short = Annotated[str, StringConstraints(max_length=300)]
_Text = Annotated[str, StringConstraints(max_length=20_000)]


class _RegisterLine(BaseModel):
    id: Annotated[str, StringConstraints(pattern=r"^[0-9a-f]{16}$")]
    name: RegisterName
    fields: Annotated[list[ExtractionFieldRequest], Field(min_length=1, max_length=20)]
    filenames: Annotated[list[RequestFilename], Field(max_length=1000)] | None = None
    tags: Annotated[list[RequestTag], Field(max_length=100)] = []
    created_at: float
    created_by: _Short


class _Source(BaseModel):
    page: int
    section: _Text
    chunk_id: _Short
    quotes: Annotated[list[_Text], Field(max_length=10)] = []


class _Value(BaseModel):
    field: _Short
    status: _Short
    value: _Text | None = None
    sources: Annotated[list[_Source], Field(max_length=100)] = []


class _RowLine(BaseModel):
    filename: RequestFilename
    content: _Short
    values: Annotated[list[_Value], Field(min_length=1, max_length=20)]
    truncated: bool = False
    prompt_cut: bool = False
    incomplete: _Text | None = None
    read_at: float | None = None


@dataclass
class RegistersPutBack:
    restored: int = 0
    # Here already, and left as they are.
    kept: int = 0
    # No room for them here (MAX_REGISTERS_PER_WORKSPACE), or not a register.
    left_out: int = 0
    # The backup has some, and this server keeps none (REGISTER_STORE_PATH).
    off: bool = False

    def notes(self) -> list[str]:
        """What wasn't put back, and why."""

        found = []
        if self.off:
            found.append("its registers were left out: they are off here (REGISTER_STORE_PATH)")
        if self.kept:
            found.append(f"kept the {_registers(self.kept)} it already has here")
        if self.left_out:
            found.append(
                f"left out {_registers(self.left_out)} (at most {MAX_REGISTERS_PER_WORKSPACE} "
                "in a workspace, or not valid here)"
            )
        return found


def _registers(count: int) -> str:
    return f"{count} register{'' if count == 1 else 's'}"


def register_lines(store: RegisterStore, workspace: str) -> Iterator[str]:
    """``workspace``'s registers. Not a row without values (it is read again wherever it
    is put back), nor how often a document couldn't be read: another server may."""

    for register in reversed(store.of_workspace(workspace)):  # oldest first
        line = {
            "id": register.id,
            "name": register.name,
            "fields": [{"name": f.name, "description": f.description} for f in register.fields],
            "filenames": None if register.filenames is None else list(register.filenames),
            "tags": list(register.tags),
            "created_at": register.created_at,
            "created_by": register.created_by,
        }
        yield _line({"register": line})
        for row in store.rows(register.id).values():
            if row.values:
                yield _line(
                    {
                        "row": {
                            "filename": row.filename,
                            "content": row.content,
                            "values": list(row.values),
                            "truncated": row.truncated,
                            "prompt_cut": row.prompt_cut,
                            "incomplete": row.incomplete,
                            "read_at": row.read_at,
                        }
                    }
                )


def _line(value: object) -> str:
    return whole_text(json.dumps(value, ensure_ascii=False)) + "\n"


def restore_registers(
    archive: zipfile.ZipFile, info: zipfile.ZipInfo, store: RegisterStore, workspace: str
) -> RegistersPutBack:
    """Put the backup's registers into ``workspace``, each with its rows or not at all.
    One that is here already is left as it is, whatever the backup's rows say."""

    done = RegistersPutBack()
    with archive.open(info) as handle:
        # A register's line, then its rows': (how many registers so far, the line).
        counted = itertools.groupby(_numbered(_lines(handle)), key=lambda pair: pair[0])
        for number, pairs in counted:
            if number == 0:
                continue  # rows of no register
            register = _register(next(pairs)[1], workspace)
            if register is None:
                done.left_out += 1
                continue
            try:
                added = store.put_back(
                    register, (row for _, line in pairs if (row := _row(line, register)))
                )
            except RegisterLimitError:
                done.left_out += 1
                continue
            done.restored += added
            done.kept += not added
    return done


def _numbered(lines: Iterator[dict[str, object]]) -> Iterator[tuple[int, dict[str, object]]]:
    registers = 0
    for line in lines:
        registers += "register" in line
        yield registers, line


def _lines(handle: IO[bytes]) -> Iterator[dict[str, object]]:
    read = 0
    # Only "\n" ends a line: a value may hold another character Python breaks lines at.
    with io.TextIOWrapper(handle, encoding="utf-8", errors="replace", newline="\n") as text:
        while line := text.readline(_LINE_MAX_CHARS):
            read += len(line)
            whole = line.endswith("\n") or len(line) < _LINE_MAX_CHARS
            while not line.endswith("\n") and (line := text.readline(_LINE_MAX_CHARS)):
                read += len(line)
            if read > _MAX_CHARS:
                logger.warning("Backup %s is too long; the rest of it was not read.", MEMBER)
                return
            try:
                value = loads_whole(line) if whole else None
            except (ValueError, RecursionError):
                continue
            if isinstance(value, dict):
                yield value


def _register(line: dict[str, object], workspace: str) -> Register | None:
    try:
        given = _RegisterLine.model_validate(line["register"])
    except ValidationError:
        return None
    return Register(
        id=given.id,
        workspace=workspace,
        name=given.name,
        fields=tuple(ExtractionField(f.name, f.description) for f in given.fields),
        filenames=None if given.filenames is None else tuple(given.filenames),
        tags=tuple(given.tags),
        created_at=given.created_at,
        created_by=given.created_by,
    )


def _row(line: dict[str, object], register: Register) -> StoredRow | None:
    try:
        given = _RowLine.model_validate(line.get("row"))
    except ValidationError:
        return None
    if not {value.field for value in given.values} <= {field.name for field in register.fields}:
        return None
    return StoredRow(
        filename=given.filename,
        content=given.content,
        values=tuple(value.model_dump() for value in given.values),
        truncated=given.truncated,
        prompt_cut=given.prompt_cut,
        incomplete=given.incomplete,
        read_at=given.read_at,
    )
