"""Images and scanned pages read with OCR, and what it needs."""

from __future__ import annotations

import io
import logging
import re
import sys
import types
from typing import Any

import pytest

from api.documents import CORE_EXTENSIONS, DocumentParseError, EmptyDocumentError
from api.parsers import image as image_parser
from api.parsers import pdf as pdf_parser
from api.parsers.common import collect_parse_warnings
from api.parsers.ocr_text import ocr_install_hint
from tests.factories import make_test_settings


def test_images_are_offered_only_with_the_ocr_extra() -> None:
    assert not {".png", ".jpg", ".tiff"} & CORE_EXTENSIONS


@pytest.fixture
def fake_ocr(monkeypatch: pytest.MonkeyPatch) -> list[tuple[int, int]]:
    """A stand-in rapidocr_onnxruntime: "reads" each image as its size."""

    seen: list[tuple[int, int]] = []

    class RapidOCR:
        def __call__(self, array: Any) -> tuple[list[Any], float]:
            height, width = array.shape[:2]
            seen.append((width, height))
            return [[None, f"Scanned page {len(seen)} text", 0.9]], 0.1

    module = types.ModuleType("rapidocr_onnxruntime")
    module.RapidOCR = RapidOCR  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, "rapidocr_onnxruntime", module)
    monkeypatch.setattr(pdf_parser, "_OCR_ENGINE", None)
    return seen


def _image(size: tuple[int, int], frames: int = 1, fmt: str = "PNG") -> bytes:
    from PIL import Image

    images = [Image.new("RGB", size, "white") for _ in range(frames)]
    buffer = io.BytesIO()
    images[0].save(buffer, format=fmt, save_all=frames > 1, append_images=images[1:])
    return buffer.getvalue()


def test_an_image_is_read_with_ocr_one_page_per_frame(fake_ocr: list[tuple[int, int]]) -> None:
    single = image_parser.parse_image_document("scan.png", _image((40, 30)))
    assert [(section.page, section.text) for section in single] == [(1, "Scanned page 1 text")]

    pages = image_parser.parse_image_document("fax.tiff", _image((40, 30), frames=3, fmt="TIFF"))
    assert [section.page for section in pages] == [1, 2, 3]

    limited = image_parser.parse_image_document(
        "fax.tiff", _image((40, 30), frames=3, fmt="TIFF"), make_test_settings(max_ocr_pages=2)
    )
    assert [section.page for section in limited] == [1, 2]


def test_a_huge_image_is_scaled_down_and_a_bad_one_refused(
    fake_ocr: list[tuple[int, int]], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(image_parser, "OCR_MAX_PAGE_PIXELS", 100)
    image_parser.parse_image_document("big.png", _image((40, 30)))
    width, height = fake_ocr[-1]
    assert width * height <= 100

    with pytest.raises(DocumentParseError, match="Could not read image"):
        image_parser.parse_image_document("bad.png", b"not an image")


def _png_header(width: int, height: int) -> bytes:
    """A PNG that only declares its size: no pixel data, a few bytes on disk."""

    import struct
    import zlib

    def chunk(kind: bytes, data: bytes) -> bytes:
        return (
            struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data))
        )

    header = struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0)
    return b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", header) + chunk(b"IEND", b"")


def test_a_declared_huge_canvas_is_refused_with_its_size(fake_ocr: list[tuple[int, int]]) -> None:
    # Over this app's limit but under Pillow's refusal: the app's check names the size.
    with pytest.raises(DocumentParseError, match="10000 x 10000 pixels"):
        image_parser.parse_image_document("bomb.png", _png_header(10_000, 10_000))
    # Past Pillow's own refusal at open: still the limit, not "could not read".
    with pytest.raises(DocumentParseError, match="megapixel limit"):
        image_parser.parse_image_document("bomb.png", _png_header(20_000, 20_000))
    assert fake_ocr == []


def test_a_tiff_frame_over_the_limit_is_skipped_not_decoded(
    fake_ocr: list[tuple[int, int]], monkeypatch: pytest.MonkeyPatch
) -> None:
    from PIL import Image

    buffer = io.BytesIO()
    small, large = Image.new("RGB", (40, 30), "white"), Image.new("RGB", (100, 100), "white")
    small.save(buffer, format="TIFF", save_all=True, append_images=[large, small])
    monkeypatch.setattr(image_parser, "MAX_IMAGE_PIXELS", 5000)

    sections = image_parser.parse_image_document("fax.tiff", buffer.getvalue())
    assert [section.page for section in sections] == [1, 3]
    assert fake_ocr == [(40, 30), (40, 30)]


def test_without_the_ocr_extra_an_image_says_how_to_get_it(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setitem(sys.modules, "rapidocr_onnxruntime", None)
    with pytest.raises(EmptyDocumentError, match=re.escape(ocr_install_hint())):
        image_parser.parse_image_document("scan.png", _image((4, 3)))


def _fake_ocr(monkeypatch: pytest.MonkeyPatch, engine: Any) -> None:
    module = types.ModuleType("rapidocr_onnxruntime")
    module.RapidOCR = object  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, "rapidocr_onnxruntime", module)
    monkeypatch.setattr("api.parsers.pdf._get_ocr_engine", lambda _cls: engine)


def _scanned_pdf() -> bytes:
    from PIL import Image

    out = io.BytesIO()
    Image.new("RGB", (400, 400), "white").save(out, format="PDF", resolution=72)
    return out.getvalue()


def test_running_out_of_parse_memory_in_ocr_is_a_memory_error_not_a_skipped_page(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Under PARSE_MEMORY_LIMIT_MB the engine's allocation failed, the page was skipped
    # as unreadable, and the document failed as "no extractable text".
    pytest.importorskip("pdfplumber")
    pytest.importorskip("PIL")
    from api.parsers.pdf import _ocr_pdf_pages, read_images

    def engine(_image: Any) -> Any:
        raise MemoryError

    _fake_ocr(monkeypatch, engine)
    with pytest.raises(MemoryError):
        _ocr_pdf_pages("s.pdf", _scanned_pdf(), [1], make_test_settings())
    from PIL import Image

    picture = io.BytesIO()
    Image.new("RGB", (50, 50), "white").save(picture, format="PNG")
    with pytest.raises(MemoryError):
        read_images([picture.getvalue()], make_test_settings(), 1)


def test_startup_warns_when_the_parse_cap_is_too_small_for_ocr(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    from api.startup.config_checks import warn_on_small_parse_memory_for_ocr

    monkeypatch.setattr("api.parsers.image.ocr_available", lambda: True)
    with caplog.at_level(logging.WARNING, logger="api.startup.config_checks"):
        warn_on_small_parse_memory_for_ocr(
            make_test_settings(parse_memory_limit_mb=2048, parse_timeout_seconds=300)
        )
        warn_on_small_parse_memory_for_ocr(
            make_test_settings(parse_memory_limit_mb=4096, parse_timeout_seconds=300)
        )
    assert [record.message[:24] for record in caplog.records] == ["PARSE_MEMORY_LIMIT_MB=20"]


def test_doctor_says_ocr_needs_more_than_the_parse_cap() -> None:
    from api.doctor import diagnose

    findings = diagnose(
        make_test_settings(parse_memory_limit_mb=2048, parse_timeout_seconds=300),
        ocr_installed=lambda: True,
        ollama_models=lambda _settings: None,
    )
    assert any(f.subject == "PARSE_MEMORY_LIMIT_MB" and f.level == "warning" for f in findings)


def _fake_ocr_engine(monkeypatch: pytest.MonkeyPatch, engine: Any) -> None:
    module = types.ModuleType("rapidocr_onnxruntime")
    module.RapidOCR = object  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, "rapidocr_onnxruntime", module)
    monkeypatch.setattr("api.parsers.pdf._get_ocr_engine", lambda _cls: engine)
    monkeypatch.setattr("api.parsers.image._get_ocr_engine", lambda _cls: engine)


def _seen_by_ocr(monkeypatch: pytest.MonkeyPatch) -> list[Any]:
    seen: list[Any] = []

    def engine(image: Any) -> Any:
        seen.append(image)
        return [[None, "Read."]], 0.0

    _fake_ocr_engine(monkeypatch, engine)
    return seen


def _encoded(image: Any, kind: str = "PNG", **options: Any) -> bytes:
    out = io.BytesIO()
    image.save(out, format=kind, **options)
    return out.getvalue()


def test_a_transparent_picture_reaches_ocr_on_white(monkeypatch: pytest.MonkeyPatch) -> None:
    image_module = pytest.importorskip("PIL.Image")
    from api.parsers.image import parse_image_document
    from api.parsers.pdf import read_images

    seen = _seen_by_ocr(monkeypatch)
    rgba = image_module.new("RGBA", (40, 20), (0, 0, 0, 0))
    rgba.paste((0, 0, 0, 255), (0, 0, 10, 20))  # a black mark at the left
    grey = rgba.convert("LA")
    palette = image_module.new("P", (40, 20), 0)
    palette.putpalette([0, 0, 0, 0, 0, 0])
    palette.paste(1, (0, 0, 10, 20))
    for content in (_encoded(rgba), _encoded(grey), _encoded(palette, transparency=0)):
        parse_image_document("p.png", content)
        read_images([content], make_test_settings(), 1)
        for page in (seen.pop(), seen.pop()):
            assert page.shape == (20, 40, 3)
            assert page[10, 5].tolist() == [0, 0, 0] and page[10, 30].tolist() == [255] * 3
    # White on transparent stays readable: it isn't put on white.
    white = image_module.new("RGBA", (40, 20), (0, 0, 0, 0))
    white.paste((255, 255, 255, 255), (0, 0, 10, 20))
    parse_image_document("p.png", _encoded(white))
    page = seen.pop()
    assert page[10, 5].tolist() == [255] * 3 and page[10, 30].tolist() == [0, 0, 0]


def test_a_phone_photo_reaches_ocr_upright(monkeypatch: pytest.MonkeyPatch) -> None:
    image_module = pytest.importorskip("PIL.Image")
    from api.parsers.image import parse_image_document

    seen = _seen_by_ocr(monkeypatch)
    photo = image_module.new("RGB", (40, 20), "white")
    exif = image_module.Exif()
    exif[0x0112] = 6  # shown turned a quarter clockwise
    parse_image_document("p.jpg", _encoded(photo, "JPEG", exif=exif))
    assert seen.pop().shape == (40, 20, 3)
    parse_image_document("p.jpg", _encoded(photo, "JPEG"))
    assert seen.pop().shape == (20, 40, 3)
    # Orientation data that can't be read leaves the picture as it is, never unread.
    monkeypatch.setattr("PIL.ImageOps.exif_transpose", lambda *_a, **_k: 1 / 0)
    (section,) = parse_image_document("p.jpg", _encoded(photo, "JPEG", exif=exif))
    assert section.text == "Read." and seen.pop().shape == (20, 40, 3)


def test_pdf_pages_ocr_did_not_read_are_reported(monkeypatch: pytest.MonkeyPatch) -> None:
    class FakePage:
        def __init__(self, number: int) -> None:
            self.number = number
            self.height = 100_000 if number == 3 else 792

        @property
        def width(self) -> float:
            if self.number == 2:
                raise ValueError("no MediaBox")
            return 100_000 if self.number == 3 else 612

        def to_image(self, resolution: float) -> Any:
            if self.number == 1:
                raise RuntimeError("unreadable")
            return types.SimpleNamespace(original=[[0]])

        def close(self) -> None:
            pass

    class FakePdf:
        pages = [FakePage(n) for n in range(1, 5)]

        def __enter__(self) -> FakePdf:
            return self

        def __exit__(self, *args: object) -> None:
            return None

    pdfplumber = types.ModuleType("pdfplumber")
    pdfplumber.open = lambda stream: FakePdf()  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, "pdfplumber", pdfplumber)
    _seen_by_ocr(monkeypatch)
    with collect_parse_warnings() as warnings:
        sections = pdf_parser._ocr_pdf_pages("scan.pdf", b"%PDF", [1, 2, 3, 4])
    assert [section.page for section in sections] == [4]
    assert len(warnings) == 3
    assert "page 1" in warnings[0] and "page 2" in warnings[1] and "Page 3" in warnings[2]
