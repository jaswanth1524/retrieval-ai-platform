"""Files made in memory: zips, backups, OLE compound files and dated Word documents."""

from __future__ import annotations

import io
import json
import struct
import zipfile
from datetime import datetime


def zip_of(files: dict[str, bytes]) -> bytes:
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        for name, content in files.items():
            archive.writestr(name, content)
    return buffer.getvalue()


def backup_zip(names: list[str]) -> bytes:
    manifest = {
        "manifest_version": 1,
        "documents": [{"filename": n, "original": f"originals/{n}", "tags": []} for n in names],
    }
    files = {"manifest.json": json.dumps(manifest).encode()}
    files.update({f"originals/{n}": f"Intro\ntext of {n}".encode() for n in names})
    return zip_of(files)


_FREE, _END, _FAT = 0xFFFFFFFF, 0xFFFFFFFE, 0xFFFFFFFD


_SECTOR = 512


def _entry(name: str, kind: int, right: int, child: int, start: int, size: int) -> bytes:
    encoded = (name + "\x00").encode("utf-16-le")
    return (
        encoded.ljust(64, b"\x00")
        + struct.pack("<HBB", len(encoded), kind, 1)
        + struct.pack("<III", _FREE, right, child)
        + b"\x00" * 16
        + struct.pack("<I", 0)
        + b"\x00" * 16
        + struct.pack("<II", start, size)
        + b"\x00" * 4
    )


def compound_file(streams: dict[str, bytes]) -> bytes:
    """A minimal OLE compound file holding ``streams`` at its root. Each stream is padded
    to 4096 bytes so it lives in regular sectors (no mini stream to write)."""

    names = sorted(streams, key=lambda n: (len(n), n.upper()))
    data = [streams[n].ljust(4096, b"\x00") for n in names]
    entries = len(names) + 1
    dir_sectors = -(-entries // 4)
    sectors_needed = 1 + dir_sectors + sum(len(d) // _SECTOR for d in data)
    assert sectors_needed <= 128
    fat = [_FAT]
    fat += [*range(2, 1 + dir_sectors), _END]
    starts, next_sector = [], 1 + dir_sectors
    for blob in data:
        count = len(blob) // _SECTOR
        starts.append(next_sector)
        fat += [*range(next_sector + 1, next_sector + count), _END]
        next_sector += count
    fat += [_FREE] * (128 - len(fat))
    directory = _entry("Root Entry", 5, _FREE, 1, _END, 0)
    for index, name in enumerate(names):
        right = index + 2 if index + 1 < len(names) else _FREE
        directory += _entry(name, 2, right, _FREE, starts[index], len(data[index]))
    directory = directory.ljust(dir_sectors * _SECTOR, b"\x00")
    header = (
        bytes.fromhex("D0CF11E0A1B11AE1")
        + b"\x00" * 16
        + struct.pack("<HHHHH", 0x3E, 3, 0xFFFE, 9, 6)
        + b"\x00" * 6
        + struct.pack("<IIII", 0, 1, 1, 0)
        + struct.pack("<IIIII", 4096, _END, 0, _END, 0)
        + struct.pack("<I", 0)
        + struct.pack("<108I", *([_FREE] * 108))
    )
    assert len(header) == _SECTOR
    return header + struct.pack("<128I", *fat) + directory + b"".join(data)


def dated_docx(
    created: datetime, modified: datetime, text: str = "The allowance is sixty euros."
) -> bytes:
    import docx

    document = docx.Document()
    document.add_paragraph(text)
    document.core_properties.created = created
    document.core_properties.modified = modified
    out = io.BytesIO()
    document.save(out)
    return out.getvalue()


def backup_of(files: dict[str, bytes]) -> bytes:
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        documents = [{"filename": name, "original": f"originals/{name}"} for name in files]
        archive.writestr(
            "manifest.json", json.dumps({"manifest_version": 1, "documents": documents})
        )
        for name, content in files.items():
            archive.writestr(f"originals/{name}", content)
    return buffer.getvalue()
