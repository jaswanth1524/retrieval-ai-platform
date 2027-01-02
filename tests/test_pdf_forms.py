"""The values of a filled-in PDF form."""

from __future__ import annotations

import io
from typing import Any

import pytest
from pypdf import PdfReader, PdfWriter
from pypdf.generic import (
    ArrayObject,
    BooleanObject,
    DictionaryObject,
    FloatObject,
    NameObject,
    NumberObject,
    TextStringObject,
)

from api.documents import DocumentSection, parse_document_bytes
from api.settings import AppSettings
from tests.factories import make_test_settings
from tests.samples import pdf_bytes


def _parse(name: str, content: bytes | str) -> list[DocumentSection]:
    data = content.encode() if isinstance(content, str) else content
    return parse_document_bytes(name, data, make_test_settings())


def _form_pdf(fields: list[dict[str, Any]], page_text: str = "Application form") -> bytes:
    writer = PdfWriter(clone_from=PdfReader(io.BytesIO(pdf_bytes([page_text]))))
    page = writer.pages[0]
    refs = ArrayObject()
    for number, field in enumerate(fields):
        widget = DictionaryObject(
            {
                NameObject("/Type"): NameObject("/Annot"),
                NameObject("/Subtype"): NameObject("/Widget"),
                NameObject("/Rect"): ArrayObject(
                    [FloatObject(v) for v in (72, 600 - 30 * number, 300, 620 - 30 * number)]
                ),
                **{NameObject(key): value for key, value in field.items()},
            }
        )
        refs.append(writer._add_object(widget))
    page[NameObject("/Annots")] = refs
    writer._root_object[NameObject("/AcroForm")] = DictionaryObject(
        {NameObject("/Fields"): refs, NameObject("/NeedAppearances"): BooleanObject(True)}
    )
    out = io.BytesIO()
    writer.write(out)
    return out.getvalue()


def _field(kind: str, name: str, value: Any = None, **more: Any) -> dict[str, Any]:
    field = {"/FT": NameObject(kind), "/T": TextStringObject(name)}
    if value is not None:
        field["/V"] = value
    return {**field, **{f"/{key}": item for key, item in more.items()}}


def test_the_values_of_a_filled_in_form_are_read() -> None:
    text = TextStringObject
    on, off = NameObject("/Yes"), NameObject("/Off")
    options = ArrayObject([ArrayObject([text("DE"), text("Germany")])])
    content = _form_pdf(
        [
            _field("/Tx", "name", text("Ana Ruiz"), TU=text("Applicant name:")),
            _field("/Tx", "empty"),
            _field("/Tx", "password", text("hunter2"), Ff=NumberObject(1 << 13)),
            _field("/Tx", "internal", text("batch 7"), F=NumberObject(2)),
            _field("/Ch", "country", text("DE"), Opt=options),
            _field("/Btn", "agree", on, AS=on),
            _field("/Btn", "newsletter", off, AS=off),
            _field("/Btn", "contract", NameObject("/Part time"), AS=NameObject("/Part time")),
        ]
    )

    (section,) = _parse("form.pdf", content)

    assert section.text.splitlines() == [
        "Application form",
        "Applicant name: Ana Ruiz",
        "country: Germany",
        "agree: yes",
        "contract: Part time",
    ]


def test_a_form_with_no_other_text_is_read(monkeypatch: pytest.MonkeyPatch) -> None:
    from api.parsers import pdf
    from api.parsers.common import EmptyDocumentError

    asked: list[list[int]] = []

    def no_ocr(filename: str, content: bytes, pages: list[int], settings: AppSettings) -> Any:
        asked.append(pages)
        raise EmptyDocumentError("OCR is not installed")

    monkeypatch.setattr(pdf, "_ocr_pdf_pages", no_ocr)
    content = _form_pdf([_field("/Tx", "name", TextStringObject("Ana Ruiz"))], page_text="")

    (section,) = _parse("form.pdf", content)

    assert section.text == "name: Ana Ruiz"
    assert asked == [[1]]  # what is drawn on the page is still looked for
