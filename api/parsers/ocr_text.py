"""What the OCR engine returns, as lines of text (OCR_MIN_CONFIDENCE and
OCR_READING_ORDER, both off by default: either changes the indexed text)."""

from __future__ import annotations

from collections.abc import Sequence
from pathlib import Path
from typing import Any

from api.settings import AppSettings


def ocr_lines(result: Sequence[Sequence[Any]] | None, settings: AppSettings) -> list[str]:
    """``result``'s lines (each ``[four corners, text, confidence]``): all of them as
    the engine lists them, or without the ones under the confidence bar, and in reading
    order — rows top to bottom, each left to right. Columns aren't told apart."""

    lines = list(result or [])
    bar = float(settings.ocr_min_confidence)
    if bar > 0:
        lines = [line for line in lines if len(line) < 3 or float(line[2]) >= bar]
    if settings.ocr_reading_order:
        lines = _reading_order(lines)
    return [str(line[1]) for line in lines]


def _reading_order(lines: list[Sequence[Any]]) -> list[Sequence[Any]]:
    placed = []
    for line in lines:
        xs = [float(corner[0]) for corner in line[0]]
        ys = [float(corner[1]) for corner in line[0]]
        placed.append(((min(ys) + max(ys)) / 2, min(xs), max(ys) - min(ys), line))
    placed.sort(key=lambda item: item[0])
    rows: list[list[tuple[float, float, float, Sequence[Any]]]] = []
    for item in placed:
        # The same row when its middle is within half a line's height of the row's first.
        if rows and item[0] - rows[-1][0][0] <= max(rows[-1][0][2], item[2]) / 2:
            rows[-1].append(item)
        else:
            rows.append([item])
    return [item[3] for row in rows for item in sorted(row, key=lambda item: item[1])]


# Mean brightness (0-255) of what a transparent picture shows, past which its ink is light.
_LIGHT_INK = 200


def on_background(picture: Any) -> Any:
    """``picture`` in RGB with what is transparent shown white — black when what it
    shows is itself nearly white. Converted as it is, a transparent PNG's black text
    came out black on black."""

    if picture.mode not in ("RGBA", "RGBa", "LA", "La", "PA") and (
        "transparency" not in picture.info
    ):
        return picture.convert("RGB")
    from PIL import Image, ImageStat

    # Premultiplied modes convert only to their own plain kind.
    plain = {"RGBa": "RGBA", "La": "LA"}.get(picture.mode)
    shown = (picture.convert(plain) if plain else picture).convert("RGBA")
    alpha = shown.getchannel("A")
    ink = ImageStat.Stat(shown.convert("L"), mask=alpha)
    light = ink.count[0] > 0 and ink.mean[0] > _LIGHT_INK
    page = Image.new("RGB", shown.size, "black" if light else "white")
    page.paste(shown, mask=alpha)
    return page


def ocr_install_hint() -> str:
    """How to get OCR where this server runs. In a container ``uv sync`` is no answer
    (there is no uv in the image, and the filesystem is read-only): the image is rebuilt
    with the extra, or the OCR image pulled."""

    if Path("/.dockerenv").exists():
        return (
            "rebuild the image with OCR (UV_EXTRAS=ocr in .env, then "
            "docker compose up --build) or pull the OCR image (DOCRAG_VERSION=<version>-ocr)"
        )
    return "uv sync --extra ocr (or pip install 'docrag[ocr]')"
