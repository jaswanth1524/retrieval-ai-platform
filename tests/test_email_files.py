"""Emails and mailboxes: bodies, character sets, headers, and messages that can't be read."""

from __future__ import annotations

from email.message import EmailMessage

import pytest

from api.documents import DocumentParseError, EmptyDocumentError, parse_document_bytes
from api.parsers.common import DocumentSection, collect_parse_warnings
from api.parsers.eml import parse_eml_document
from api.parsers.mbox import parse_mbox_document
from tests.factories import make_test_settings
from tests.helpers.files import compound_file
from tests.samples import mbox_bytes


def _parse(name: str, content: bytes, **settings: object) -> list:  # type: ignore[type-arg]
    return parse_document_bytes(name, content, make_test_settings(**settings))


def test_a_mailbox_is_one_page_per_message() -> None:
    content = mbox_bytes(
        [("Hello", "First line.\nFrom the start, escaped."), ("Second", "More text.")]
    )

    sections = _parse("box.mbox", content)

    assert {s.page for s in sections} == {1, 2}
    bodies = [s.text for s in sections if not s.text.startswith("Subject:")]
    assert bodies[0] == "First line.\nFrom the start, escaped."
    with pytest.raises(DocumentParseError, match="not an mbox"):
        _parse("not.mbox", b"Subject: hi\n\nbody")


def _email(
    body: str,
    *,
    headers: str = "From: ada@example.com\nSubject: Leave\n",
    content_type: str = "text/plain; charset=utf-8",
) -> bytes:
    return (f"{headers}MIME-Version: 1.0\nContent-Type: {content_type}\n\n{body}\n").encode()


def test_an_unknown_charset_is_read_as_utf8_rather_than_failing() -> None:
    sections = parse_eml_document(
        "a.eml", _email("Leave starts Monday.", content_type="text/plain; charset=x-made-up")
    )
    assert "Leave starts Monday." in sections[-1].text


def test_an_html_body_with_no_text_leaves_the_headers() -> None:
    sections = parse_eml_document(
        "a.eml", _email("<html><body>   </body></html>", content_type="text/html")
    )
    assert len(sections) == 1 and "ada@example.com" in sections[0].text


def test_an_email_with_no_headers_and_no_text_is_empty() -> None:
    with pytest.raises(EmptyDocumentError):
        parse_eml_document("a.eml", _email("   ", headers=""))


def test_a_parser_crash_is_a_parse_error(monkeypatch: pytest.MonkeyPatch) -> None:
    import api.parsers.eml as eml

    class Broken:
        def __init__(self, **_: object) -> None:
            pass

        def parsebytes(self, content: bytes) -> object:
            raise ValueError("boom")

    monkeypatch.setattr(eml, "BytesParser", Broken)
    with pytest.raises(DocumentParseError):
        parse_eml_document("a.eml", b"x")


def test_a_mailbox_skips_unreadable_messages_and_says_so() -> None:
    mailbox = (
        b"From ada@example.com Mon Jan  1 00:00:00 2024\n"
        + _email("First message.")
        + b"\nFrom bob@example.com Mon Jan  1 00:00:00 2024\n"
        + _email("   ", headers="")
    )
    with collect_parse_warnings() as warnings:
        sections = parse_mbox_document("box.mbox", mailbox)
    assert {section.page for section in sections} == {1}
    assert warnings == ["1 message(s) had no readable text."]


def test_a_mailbox_with_no_readable_message_is_empty() -> None:
    mailbox = b"From x Mon Jan  1 00:00:00 2024\n" + _email("  ", headers="")
    with pytest.raises(EmptyDocumentError):
        parse_mbox_document("box.mbox", mailbox)


def test_an_unescaped_from_line_in_a_body_does_not_split_the_message() -> None:
    from api.parsers.mbox import parse_mbox_document

    content = (
        b"From a@example.com Mon Jan  1 00:00:00 2024\n"
        b"Subject: one\n\nFirst line.\nFrom here on, the body goes on.\n\n"
        b"From b@example.com Mon Jan  1 00:00:00 2024\n"
        b"Subject: two\n\nSecond message.\n"
    )
    pages = {section.page for section in parse_mbox_document("box.mbox", content)}
    assert pages == {1, 2}
    crlf = content.replace(b"\n", b"\r\n")
    assert {s.page for s in parse_mbox_document("box.mbox", crlf)} == {1, 2}


def _text(filename: str, content: bytes) -> str:
    return "\n\n".join(section.text for section in parse_document_bytes(filename, content))


_BAD_HEADERS = ["From: =?utf-8?q??=", "Cc: \u00e9@[;\u00e9", "To: x:;\r\n\t;,=?utf-8?q??=Name"]


@pytest.mark.parametrize("header", _BAD_HEADERS)
def test_a_malformed_mail_header_does_not_fail_the_mailbox(header: str) -> None:
    # The standard library raises AttributeError and IndexError on these.
    bad = f"Subject: Odd\r\n{header}\r\n\r\nOdd body\r\n".encode()
    assert "Odd body" in _text("a.eml", bad)
    good = b"Subject: Fine\r\n\r\nFine body\r\n"
    mailbox = b"From a\r\n" + bad + b"\r\nFrom b\r\n" + good
    text = _text("a.mbox", mailbox)
    assert "Odd body" in text and "Fine body" in text


def _all(sections: list[DocumentSection]) -> str:
    return "\n".join(section.text for section in sections)


def test_a_blank_plain_part_does_not_hide_the_html_body() -> None:
    message = EmailMessage()
    message["Subject"] = "Q3 invoice"
    message["From"] = "ada@example.com"
    message.set_content(" \n\u200b\n")
    message.add_alternative("<p>Pay 4,200 euros by Friday.</p>", subtype="html")
    text = _all(parse_document_bytes("invoice.eml", bytes(message)))
    assert "Pay 4,200 euros by Friday." in text


BODY = "Café Zürich — 45 €"


_META = '<html><head><meta charset="{}"></head><body><p>{}</p></body></html>'


@pytest.mark.parametrize(
    ("content_type", "body"),
    [
        ("text/plain", BODY.encode()),
        ("text/plain", BODY.encode("cp1252")),
        ("text/plain; charset=us-ascii", BODY.encode()),
        ("text/html", f"<p>{BODY}</p>".encode()),
        ("text/html", _META.format("windows-1252", BODY).encode("cp1252")),
        ("text/html", _META.format("iso-8859-1", BODY).encode("cp1252")),
        # A codec of Python's that decodes nothing.
        ("text/html", _META.format("undefined", BODY).encode()),
    ],
)
def test_an_email_body_without_a_usable_charset_is_read(content_type: str, body: bytes) -> None:
    raw = (
        b"Subject: Lunch\nFrom: ada@example.com\nMIME-Version: 1.0\n"
        b"Content-Type: " + content_type.encode() + b"\nContent-Transfer-Encoding: 8bit\n\n" + body
    )
    assert BODY in _all(parse_document_bytes("lunch.eml", raw))
    mailbox = b"From ada@example.com Mon Jan  1 09:00:00 2024\n" + raw + b"\n"
    assert BODY in _all(parse_document_bytes("lunch.mbox", mailbox))


def test_a_declared_email_charset_is_still_followed() -> None:
    raw = (
        b"Subject: Leave\nMIME-Version: 1.0\nContent-Type: text/plain; charset=koi8-r\n"
        b"Content-Transfer-Encoding: 8bit\n\n" + "Отпуск 28 дней".encode("koi8-r")
    )
    assert "Отпуск 28 дней" in _all(parse_document_bytes("leave.eml", raw))


def test_an_outlook_html_body_is_read_in_the_charset_it_declares() -> None:
    def message(html: bytes) -> bytes:
        return compound_file({"__substg1.0_0037001E": b"Lunch", "__substg1.0_10130102": html})

    declared = _META.format("windows-1252", BODY).encode("cp1252")
    assert BODY in _all(parse_document_bytes("lunch.msg", message(declared)))
    assert BODY in _all(parse_document_bytes("u.msg", message(f"<p>{BODY}</p>".encode())))
    # One that reads as binary costs the body its text, never the message.
    binary = message(b"<p>" + b"\x01\x02\x03\x04" * 200 + b"</p>")
    assert "Subject: Lunch" in _all(parse_document_bytes("b.msg", binary))


def _sections(name: str, content: bytes | str) -> list[DocumentSection]:
    data = content.encode() if isinstance(content, str) else content
    return parse_document_bytes(name, data, make_test_settings())


def _parsed_text(name: str, content: bytes | str) -> str:
    return "\n\n".join(section.text for section in _sections(name, content))


def _part(kind: str, text: str, headers: str = "") -> str:
    return f"--b\r\nContent-Type: {kind}; charset=utf-8\r\n{headers}\r\n{text}\r\n"


def _mixed(*parts: str) -> str:
    return (
        "Subject: Leave\r\nMIME-Version: 1.0\r\n"
        'Content-Type: multipart/mixed; boundary="b"\r\n\r\n' + "".join(parts) + "--b--\r\n"
    )


def test_a_mailing_list_footer_does_not_replace_the_message() -> None:
    text = _parsed_text(
        "leave.eml",
        _mixed(
            _part("text/html", "<p>Leave is 28 days.</p>"),
            _part("text/plain", "To unsubscribe, write to the list."),
        ),
    )
    assert text.index("Leave is 28 days.") < text.index("To unsubscribe")


def test_an_alternative_is_read_once_and_attachments_are_not() -> None:
    message = EmailMessage()
    message["Subject"] = "Leave"
    message.set_content("Leave is 28 days.")
    message.add_alternative("<p>Leave is <b>28</b> days.</p>", subtype="html")
    message.add_attachment("secret,notes", filename="notes.csv")
    message.add_attachment("inline notes", filename="inline.txt", disposition="inline")

    text = _parsed_text("leave.eml", message.as_bytes())

    assert text.count("28 days") == 1
    assert "notes" not in text


def test_a_message_whose_only_text_has_a_file_name_is_still_read() -> None:
    """Guards what worked."""

    part = _part("text/plain", "Leave is 28 days.", 'Content-Disposition: inline; filename="a"\r\n')
    assert "28 days" in _parsed_text("leave.eml", _mixed(part))
