"""Markdown table rows that name their columns, and code that keeps its lines."""

from __future__ import annotations

from typing import Any

import pytest

from api.chunking import HeuristicTokenCounter
from api.citations import attach_spans, source_citations
from api.context_expansion import _strip_overlap
from api.documents import chunk_sections, chunking_fingerprint, parse_document_bytes
from api.reranking import RerankedChunk
from tests.factories import make_test_settings


def _passages(name: str, text: str, **settings: Any) -> list[str]:
    sections = parse_document_bytes(name, text.encode())
    chosen = make_test_settings(**{"chunk_overlap_tokens": 0, **settings})
    return [chunk.text for chunk in chunk_sections(sections, chosen, HeuristicTokenCounter())]


TABLE = """# Stock

Prices exclude VAT.

| Name | City | Count |
|:-----|:----:|------:|
| Item 1 | Oslo. Or Bergen. | 5 |
| Item 2 |  | 7 \\| 8 |
What follows is no row.
"""


def test_every_table_row_names_its_columns() -> None:
    """The fourth passage of a long table said "| Item 22 | Oslo | 5 |", of what nobody
    could tell."""

    [text] = _passages("stock.md", TABLE)
    assert text.splitlines() == [
        "# Stock Prices exclude VAT.",
        "| Name: Item 1; City: Oslo. Or Bergen.; Count: 5",
        "| Name: Item 2; Count: 7 | 8",
        "What follows is no row.",
    ]
    rows = "".join(f"| Item {n} | Oslo | {n} |\n" for n in range(60))
    long = _passages(
        "stock.md", f"| Name | City | Count |\n|--|--|--|\n{rows}", chunk_size_tokens=90
    )
    assert len(long) > 3 and all("Name: Item" in each and "Count: " in each for each in long)


@pytest.mark.parametrize(
    "text",
    [
        # Not tables: no rule under it, another number of columns, no row with anything.
        "a | b\nc | d",
        "| a | b |\n|---|\n| 1 | 2 |",
        "| a | b |\n|---|---|",
        "Costs | benefits\n\n---\n\nText.",
    ],
)
def test_what_is_no_table_stays_as_it_is(text: str) -> None:
    assert ": " not in "".join(_passages("a.md", text))


def test_tables_without_outer_bars_or_names() -> None:
    assert _passages("a.md", "a | b\n--- | ---\n1 | 2") == ["| a: 1; b: 2"]
    assert _passages("a.md", "| | |\n|--|--|\n| Phone | 12 |") == ["| Phone | 12"]
    assert _passages("a.md", "| a | |\n|--|--|\n| 1<br>2 | 3 |") == ["| a: 1 2; col2: 3"]


def test_a_column_nobody_filled_in_is_still_named() -> None:
    [text] = _passages("a.md", "| Task | Done |\n|---|---|\n| Lock up | |\n| Lights | |")
    assert text.splitlines() == ["| Task | Done", "| Task: Lock up", "| Task: Lights"]


def test_a_table_inside_code_is_code() -> None:
    [text] = _passages("a.md", "Write:\n\n```\n| a | b |\n|---|---|\n| 1 | 2 |\n```\n")
    assert "| 1 | 2 |" in text and "a: 1" not in text


GUIDE = """# Start

Run this. Then wait:

```bash
docker run \\
    --name x

if true; then
\techo "one. Two"
fi
```
After it. Another sentence.
"""


def test_fenced_code_keeps_its_lines() -> None:
    [text] = _passages("guide.md", GUIDE)
    assert (
        '```bash\ndocker run \\\n    --name x\n\nif true; then\n\techo "one. Two"\nfi\n```\n'
        in text
    )
    assert text.startswith("# Start Run this. Then wait:\n```bash")
    assert text.endswith("\nAfter it. Another sentence.")


YAML = "services:\n  api:\n    image: x\n\n  db:\n    image: y\n    ports:\n      - 1\n"


def test_configuration_and_code_keep_their_indentation() -> None:
    assert _passages("a.yaml", YAML) == [YAML.rstrip()]
    code = "class A:\n    def one(self):\n        # One. Then more.\n        return 1\n"
    more = "\n    def two(self):\n        return 2\n"
    assert _passages("a.py", code + more) == [(code + more).rstrip()]
    log = "10:00:00 INFO   started. Ready\n10:00:01 ERROR  disk full\n"
    assert _passages("a.log", log) == [log.rstrip()]


def test_a_passage_of_code_starts_and_ends_at_a_line() -> None:
    lines = [f"    value_{n} = compute({n}, scale={n * 2})" for n in range(40)]
    passages = _passages("a.py", "def f():\n" + "\n".join(lines), chunk_size_tokens=80)
    assert len(passages) > 3
    assert all(
        line in lines or line == "def f():" for text in passages for line in text.split("\n")
    )
    assert passages[1].startswith("    value_")  # its own first line's too


def test_a_line_longer_than_a_passage_is_cut() -> None:
    long = "    data = " + " ".join(f"word{n}" for n in range(200))
    passages = _passages("a.py", f"x = 1\n{long}\ny = 2", chunk_size_tokens=60)
    assert passages[0] == "x = 1" and passages[1].startswith("    data = word0 ")
    assert " ".join(" ".join(passages).split()) == " ".join(f"x = 1 {long} y = 2".split())


def test_prose_beside_it_is_as_it_was() -> None:
    prose = "Hard  \nbreaks join. As before.\n\n1. First step. Do it.\n2. Second."
    plain = _passages("a.md", f"# A\n\n{prose}")
    assert plain == ["# A Hard breaks join. As before. 1. First step. Do it. 2. Second."]
    [beside] = _passages("a.md", f"# A\n\n{prose}\n\n```\ncode\n```")
    assert beside == f"{plain[0]}\n```\ncode\n```"


def test_a_notebook_keeps_its_code() -> None:
    notebook = (
        '{"cells": [{"cell_type": "code", "metadata": {}, "outputs": [], "source": '
        '["def f():\\n", "    return 1"]}], "metadata": {"language_info": {"name": "python"}}, '
        '"nbformat": 4, "nbformat_minor": 5}'
    )
    assert "def f():\n    return 1" in _passages("a.ipynb", notebook)[0]


@pytest.mark.parametrize(
    ("name", "text", "answer", "quote"),
    [
        (
            "a.log",
            "9:01 INFO  job 1 done\n9:02 ERROR paper jam",
            "A paper jam.",
            "9:02 ERROR paper jam",
        ),
        (
            "a.md",
            "Close it. Start again:\n```\nsudo systemctl restart desk\njournalctl -u desk\n```",
            "Run systemctl restart desk.",
            "sudo systemctl restart desk",
        ),
        (
            "stock.md",
            TABLE,
            "Item 2 has a count of 7 | 8.",
            "| Name: Item 2; Count: 7 | 8",
        ),
    ],
)
def test_a_citation_quotes_the_line(name: str, text: str, answer: str, quote: str) -> None:
    """It quoted the whole file, which was one sentence to it."""

    [passage] = _passages(name, text, chunk_size_tokens=448)
    ranked = RerankedChunk(
        point_id="p",
        filename=name,
        page=1,
        section="s",
        chunk_id="c",
        text=passage,
        retrieval_score=0.1,
        rerank_score=0.9,
    )
    [cited] = attach_spans(f"{answer[:-1]} [1].", source_citations([ranked]), [ranked])
    assert [span.quote for span in cited.spans] == [quote]


def test_a_neighbour_keeps_the_indentation_of_its_first_new_line() -> None:
    shared = "    first = compute_the_first_value()"
    rest = _strip_overlap(f"def f():\n{shared}", f"{shared}\n    second = 2", 50)
    assert rest == "    second = 2"


def test_mail_is_stale_only_where_attachments_are_indexed() -> None:
    off, on = (make_test_settings(index_email_attachments=value) for value in (False, True))
    assert chunking_fingerprint(off, "a.eml") != chunking_fingerprint(on, "a.eml")
