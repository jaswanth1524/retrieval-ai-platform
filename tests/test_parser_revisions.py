"""Which file types an upgrade lists as out of date: those whose text is read differently,
and no other."""

from __future__ import annotations

import pytest

from api.documents import PARSER_REVISIONS


@pytest.mark.parametrize(
    ("revision", "names"),
    [
        # Rows and list items kept whole, layout tables, Word headings in own styles.
        (2, "docx docm pptx pptm odt odp html htm eml msg mbox epub"),
        (3, "xlsx xlsm"),  # two tables on a sheet, fifteen digits
        (1, "csv tsv ods rtf xml"),
        # Table rows that name their columns, code that keeps its lines.
        (1, "md markdown ipynb txt py yaml yml toml ini log ts sh sql"),
        (0, "pdf json jsonl srt rst tex"),
    ],
)
def test_only_types_read_differently_are_raised(revision: int, names: str) -> None:
    assert {name: PARSER_REVISIONS.get(f".{name}", 0) for name in names.split()} == dict.fromkeys(
        names.split(), revision
    )
