"""A long web page is read in time that grows with its length, not with its square."""

from __future__ import annotations

from typing import Any

import pytest
from bs4.element import Tag

from api.documents import parse_document_bytes


@pytest.mark.parametrize("block", ["<p>Paragraph {}.</p>", "<li>Item {}</li>", "Line {}<br>"])
def test_a_page_of_many_blocks_does_not_search_for_each_among_all(
    block: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    looked_through = 0
    index = Tag.index

    def counted(self: Tag, element: Any) -> int:
        nonlocal looked_through
        found = index(self, element)
        looked_through += found
        return found

    monkeypatch.setattr(Tag, "index", counted)
    count = 1500
    page = "".join(block.format(number) for number in range(count))
    sections = parse_document_bytes("page.html", f"<html><body>{page}</body></html>".encode())
    assert len(sections[0].text.split("\n\n")) == count
    assert looked_through < 20 * count
