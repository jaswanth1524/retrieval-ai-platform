"""Pass 52: text files in other alphabets that aren't UTF-8."""

from __future__ import annotations

import pytest

from api.documents import parse_document_bytes
from api.parsers.common import DocumentParseError
from api.parsers.text import read_text

RUSSIAN = "Договор аренды вступает в силу с первого января. Ключи хранятся у администратора.\n"
GREEK = "Η σύμβαση μίσθωσης ισχύει από την πρώτη Ιανουαρίου. Η στάθμευση είναι δωρεάν.\n"
JAPANESE = (
    "賃貸契約は一月一日から有効です。来客用の駐車場は無料です。鍵は管理者が保管しています。\n"
)
CHINESE = "租赁合同自一月一日起生效。访客停车免费。钥匙由大楼管理员保管，休假须提前两周商定。\n"


@pytest.mark.parametrize(
    ("text", "encoding"),
    [
        (RUSSIAN, "cp1251"),
        (RUSSIAN, "koi8_r"),
        (GREEK, "cp1253"),
        (JAPANESE, "cp932"),
        (CHINESE, "gb18030"),
        ("Invoice 2026, ref. AB-12\n" + RUSSIAN, "cp1251"),
        # Longer than the part looked at, with no line to cut at.
        (JAPANESE.strip() * 1500, "cp932"),
    ],
)
def test_text_in_another_alphabet_is_read(text: str, encoding: str) -> None:
    """It was indexed as "Ïðèâåò", without a word, and never found."""

    assert read_text(text.encode(encoding)) == text
    section = parse_document_bytes("a.txt", text.encode(encoding))[0]
    assert section.text.startswith(text[:20])


@pytest.mark.parametrize(
    "text",
    [
        "Größe und Maß: Über Äpfel, Öl und Übermut.",
        "Où est l'élève âgé? À côté, près de l'hôtel.",
        "Årsmöte på Öland: ägg, ål, öl, åäö, åäö",
        "5,00 €\n6,00 €\n7,50 €\n" * 20,
        "£1.20 – £3.40\n" * 30,
        "1,5 µm\n" * 30,
        "Ø 12\nØ 14\n" * 20,
        "1º\n2ª\n" * 20,
        "ÄÖÜ ÄÖÜ ÄÖÜ ÄÖÜ",
        "Ö 8 é\nµ 4 Å\nÜ 3 Ø\nß 5 ñ\nä 7 ü\nö 2 è\nà 9 ç\n",
    ],
)
def test_western_text_is_read_as_before(text: str) -> None:
    assert read_text(text.encode("cp1252")) == text


def test_a_binary_file_is_still_refused() -> None:
    image = b"\x89PNG\r\n\x1a\n" + bytes(range(256)) * 40
    with pytest.raises(DocumentParseError, match="binary"):
        parse_document_bytes("photo.txt", image)
