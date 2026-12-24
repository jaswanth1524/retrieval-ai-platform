"""Images (scans, photos of pages, screenshots), read with OCR — only when the
optional ``ocr`` extra is installed; without it the formats aren't offered at all."""

from __future__ import annotations

import importlib.util
import logging
import warnings
from io import BytesIO
from typing import Any

from api.parsers.common import (
    DocumentParseError,
    DocumentSection,
    EmptyDocumentError,
    infer_section,
    normalize_text,
    note_parse_warning,
)
from api.parsers.ocr_text import ocr_install_hint, ocr_lines, on_background
from api.parsers.pdf import OCR_MAX_PAGE_PIXELS, _get_ocr_engine
from api.settings import AppSettings

logger = logging.getLogger(__name__)

IMAGE_EXTENSIONS = frozenset({".png", ".jpg", ".jpeg", ".tif", ".tiff"})

# An image (or a TIFF frame) declaring more pixels than this is refused before it is
# decoded: a small file can declare a huge canvas (a decompression bomb). Below
# Pillow's own threshold (about 89M pixels warns, 179M refuses at open), so this
# check, with its message, is the one that decides.
MAX_IMAGE_PIXELS = 80_000_000


def ocr_available() -> bool:
    """Whether the ``ocr`` extra is installed, so images can be read at all."""

    return importlib.util.find_spec("rapidocr_onnxruntime") is not None


_EXIF_ORIENTATION = 0x0112


def _upright(frame: Any) -> Any:
    """``frame`` turned as its EXIF orientation says viewers show it (a phone stores a
    portrait photo sideways); as it is when it has none, or one that can't be read."""

    from PIL import ImageOps

    try:
        if frame.getexif().get(_EXIF_ORIENTATION, 1) == 1:
            return frame
        return ImageOps.exif_transpose(frame)
    except MemoryError:
        raise
    except Exception:  # noqa: BLE001 - a sideways picture is still worth reading
        logger.info("An image's orientation could not be read.", exc_info=True)
        return frame


def parse_image_document(
    filename: str, content: bytes, settings: AppSettings | None = None
) -> list[DocumentSection]:
    """OCR an image; each frame of a multi-page TIFF is a page, up to ``max_ocr_pages``.

    A frame larger than a PDF page is allowed to be (``OCR_MAX_PAGE_PIXELS``) is scaled
    down before OCR, the same bound the PDF path keeps.
    """

    try:
        import numpy as np
        from PIL import Image, ImageSequence
        from rapidocr_onnxruntime import RapidOCR
    except ImportError as exc:
        raise EmptyDocumentError(
            f"Image '{filename}' can only be read with OCR. Install it with: {ocr_install_hint()}."
        ) from exc

    limits = settings if settings is not None else AppSettings.model_construct()
    max_pages = int(limits.max_ocr_pages)
    too_big = DocumentParseError(
        f"Image '{filename}' is over the {MAX_IMAGE_PIXELS // 1_000_000} megapixel limit."
    )
    try:
        with warnings.catch_warnings():
            # Pillow's own bomb warning: the size check below says it better.
            warnings.simplefilter("ignore", Image.DecompressionBombWarning)
            image = Image.open(BytesIO(content))
        width, height = image.size
    except Image.DecompressionBombError as exc:
        raise too_big from exc
    except Exception as exc:  # UnidentifiedImageError, a truncated header, ...
        raise DocumentParseError(f"Could not read image '{filename}'.") from exc
    if width * height > MAX_IMAGE_PIXELS:
        image.close()
        raise DocumentParseError(
            f"Image '{filename}' is {width} x {height} pixels, over the "
            f"{MAX_IMAGE_PIXELS // 1_000_000} megapixel limit."
        )

    engine = _get_ocr_engine(RapidOCR)
    sections: list[DocumentSection] = []
    with image:
        for number, frame in enumerate(ImageSequence.Iterator(image), start=1):
            if number > max_pages:
                logger.warning(
                    "Image %s: only its first %d pages were read (MAX_OCR_PAGES).",
                    filename,
                    max_pages,
                )
                note_parse_warning(f"Only its first {max_pages} pages were read (MAX_OCR_PAGES).")
                break
            # Each frame of a TIFF declares its own size; only the first was checked.
            if frame.width * frame.height > MAX_IMAGE_PIXELS:
                logger.warning(
                    "Image %s: page %d is %d x %d pixels, over the %d megapixel limit; "
                    "skipping it.",
                    filename,
                    number,
                    frame.width,
                    frame.height,
                    MAX_IMAGE_PIXELS // 1_000_000,
                )
                note_parse_warning(f"Page {number} is too large to read and was skipped.")
                continue
            try:
                page = on_background(_upright(frame))
                pixels = page.width * page.height
                if pixels > OCR_MAX_PAGE_PIXELS:
                    scale = (OCR_MAX_PAGE_PIXELS / pixels) ** 0.5
                    page = page.resize((int(page.width * scale), int(page.height * scale)))
                result, _ = engine(np.array(page))
            except MemoryError:
                raise  # out of PARSE_MEMORY_LIMIT_MB: a named error, not a skipped page
            except Exception:  # noqa: BLE001 - a boundary: any failure here is handled, not raised
                logger.warning(
                    "Image %s: OCR failed on page %d; skipping it.", filename, number, exc_info=True
                )
                note_parse_warning(f"OCR failed on page {number}: not read.")
                continue
            text = normalize_text("\n".join(ocr_lines(result, limits)))
            if text:
                sections.append(
                    DocumentSection(
                        filename=filename, page=number, section=infer_section(text), text=text
                    )
                )
    if not sections:
        raise EmptyDocumentError(f"OCR found no text in image '{filename}'.")
    return sections
