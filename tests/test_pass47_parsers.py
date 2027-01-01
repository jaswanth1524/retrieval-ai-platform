"""Pass 47: text left out of files, or put under the wrong heading (each test fails on the
code before, except those that say they guard what already worked)."""

from __future__ import annotations

import zipfile

import pytest

from api.routes.documents_write import _silently_skipped
from tests.test_url_fetch import fetch, ok

# ---- B1: every text of an email ------------------------------------------------------------


# ---- B2: values typed into a PDF form -------------------------------------------------------


# ---- B3: a table file whose first cell is empty ---------------------------------------------


# ---- B4 and B5: HTML tables and inline markup -----------------------------------------------


# ---- B6 and B11: Word ----------------------------------------------------------------------


# ---- B7: who speaks in a transcript ---------------------------------------------------------


# ---- B8: PowerPoint shapes that were passed over ---------------------------------------------


# ---- B9: pictures written into Markdown -----------------------------------------------------


# ---- B10: files fetched by URL ----------------------------------------------------------------


def test_a_fetched_file_is_re_encoded_only_when_it_is_read_as_text() -> None:
    rtf = rb"{\rtf1\ansi Leave is 28 days.}"
    kept = fetch("https://example.com/a.rtf", ok(rtf, "text/rtf; charset=windows-1252"))
    assert kept.content == rtf
    page = fetch(
        "https://example.com/a.html",
        ok("<p>Café</p>".encode("cp1252"), "text/html; charset=cp1252"),
    )
    assert page.content == b"\xef\xbb\xbf<p>Caf\xc3\xa9</p>"


# ---- B12: a model that reads fewer tokens -----------------------------------------------------


# ---- B13: hidden folders in a zip ---------------------------------------------------------------


@pytest.mark.parametrize(
    ("name", "skipped"),
    [
        ("notes/.obsidian/templates.md", True),
        (".git/HEAD.txt", True),
        ("a\\.trash\\old.md", True),
        ("__MACOSX/a.md", True),
        ("notes/.hidden.md", True),
        ("./notes/a.md", False),
        ("notes/v1.2/a.md", False),
    ],
)
def test_a_zips_hidden_folders_are_left_out(name: str, skipped: bool) -> None:
    assert _silently_skipped(zipfile.ZipInfo(name)) is skipped
