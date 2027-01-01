"""Tab-separated, JSON Lines, XML, notebook and other text files, and front matter tags."""

from __future__ import annotations

import functools
import json

import pytest
from fastapi.testclient import TestClient
from qdrant_client import QdrantClient

from api.dependencies import clear_dependency_caches
from api.documents import SUPPORTED_EXTENSIONS, DocumentParseError, parse_document_bytes
from api.parsers.common import EmptyDocumentError, front_matter_tags
from tests.factories import make_test_settings
from tests.routes_http.support import hermetic_app, make_settings, upload_and_wait, wait_until
from tests.samples import ipynb_bytes


def _parse(name: str, content: bytes, **settings: object) -> list:  # type: ignore[type-arg]
    return parse_document_bytes(name, content, make_test_settings(**settings))


def test_a_notebook_reads_as_markdown_with_its_code_and_without_outputs() -> None:
    content = ipynb_bytes([("markdown", "# Intro\nWhy."), ("code", "print(1)"), ("raw", "x")])

    sections = _parse("n.ipynb", content)
    text = "\n".join(section.text for section in sections)

    assert sections[0].section == "Intro"
    assert "```python\nprint(1)\n```" in text and "SECRET OUTPUT" not in text
    with pytest.raises(DocumentParseError):
        _parse("bad.ipynb", b"{not json")
    with pytest.raises(DocumentParseError, match="no cells"):
        _parse("bad.ipynb", json.dumps({"cells": "x"}).encode())
    with pytest.raises(EmptyDocumentError):
        _parse("empty.ipynb", json.dumps({"cells": []}).encode())


def _sections(name: str, content: bytes) -> list:  # type: ignore[type-arg]
    return parse_document_bytes(name, content, make_test_settings())


def test_a_code_cell_holding_a_fence_stays_code() -> None:
    from tests.samples import ipynb_bytes

    code = 'print("""\n```\n""")\n# not a heading'
    sections = _sections("nb.ipynb", ipynb_bytes([("markdown", "# Notebook"), ("code", code)]))
    assert [section.section for section in sections] == ["Notebook"]
    assert "# not a heading" in sections[0].text


def _texts(name: str, content: bytes) -> list[str]:
    return [section.text for section in parse_document_bytes(name, content)]


def test_tab_separated_rows_keep_commas_inside_a_cell() -> None:
    assert _texts("r.tsv", b"city\tcap\nParis\t180\nOslo, Norway\t210\n") == [
        "city: Paris; cap: 180\ncity: Oslo, Norway; cap: 210"
    ]


def test_json_lines_are_one_section_per_record_and_a_bad_line_is_named() -> None:
    assert _texts("t.jsonl", b'{"id": 1, "t": "a"}\n\n{"id": 2}\n') == [
        "Record 1 › id: 1\nRecord 1 › t: a",
        "Record 2 › id: 2",
    ]
    with pytest.raises(DocumentParseError, match="line 2"):
        parse_document_bytes("bad.jsonl", b'{"a": 1}\nnope\n')


def test_xml_is_read_for_its_text_and_a_dtd_is_refused() -> None:
    prose = b"<a><p>Book it early.</p><p>Then pay.</p></a>"
    assert _texts("f.xml", prose) == ["Book it early.", "Then pay."]
    with pytest.raises(DocumentParseError, match="DTD"):
        parse_document_bytes("x.xml", b'<!DOCTYPE a [<!ENTITY x "y">]><a>&x;</a>')


@pytest.mark.parametrize(
    "suffix",
    [".log", ".ini", ".conf", ".cfg", ".org", ".css", ".php", ".cs", ".kt", ".swift", ".lua"],
)
def test_more_text_and_code_types_are_read_as_text(suffix: str) -> None:
    assert suffix in SUPPORTED_EXTENSIONS
    assert _texts(f"a{suffix}", b"first block\n\nsecond block\n") == ["first block", "second block"]


def test_front_matter_tags_are_read_inline_or_as_a_block() -> None:
    assert front_matter_tags(b"---\ntitle: X\ntags: [hr, 'policy']\n---\n# Body") == [
        "hr",
        "policy",
    ]
    assert front_matter_tags(b"---\ntags:\n  - hr\n  - travel\nauthor: me\n---\n") == [
        "hr",
        "travel",
    ]
    assert front_matter_tags(b"---\ntags: a, b\n...\n") == ["a", "b"]
    assert front_matter_tags(b"# no front matter\ntags: x") == []
    assert front_matter_tags(b"---\ntags: [never, closed]\n") == []


def test_front_matter_tags_tag_a_markdown_document_only_when_turned_on(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    content = b"---\ntags: [hr, travel]\n---\n# Travel\nBook ahead."
    for enabled, expected in ((False, {}), (True, {"t.md": ["hr", "travel"]})):
        clear_dependency_caches()
        app = hermetic_app(make_settings(front_matter_tags=enabled), QdrantClient(":memory:"))
        with TestClient(app) as client:
            upload_and_wait(client, "t.md", content)
            assert client.get("/documents").json()["tags"] == expected
            if enabled:
                # Tags given with the upload win over the front matter.
                accepted = client.post(
                    "/documents", files={"file": ("t.md", content)}, data={"tags": ["mine"]}
                )
                status = f"/documents/jobs/{accepted.json()['job_id']}"
                wait_until(functools.partial(_done, client, status))
                assert client.get("/documents").json()["tags"] == {"t.md": ["mine"]}
        clear_dependency_caches()


def _done(client: TestClient, status: str) -> bool:
    return bool(client.get(status).json()["state"] == "done")
