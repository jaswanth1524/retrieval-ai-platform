"""Pass 26: answer-changing options, each off by default (and, off, changing nothing)."""

from __future__ import annotations

import io
from collections.abc import Sequence
from datetime import UTC, datetime
from typing import Any

import pytest
from qdrant_client import QdrantClient

from api.answer_cache import answer_cache_key
from api.documents import chunking_fingerprint, document_date, parse_document_bytes
from api.parsers import pdf as pdf_parser
from api.prompting import format_context_chunk
from api.repository import PassageFilter
from api.reranking import RerankedChunk, rerank_candidates_detailed
from api.retrieval import RetrievedChunk
from tests.factories import make_test_settings
from tests.samples import pdf_bytes

OPTIONS = {
    "source_page_ranges": True,
    "source_dates_in_prompt": True,
    "pdf_table_rows": True,
    "ocr_min_confidence": 0.5,
    "ocr_reading_order": True,
    "ocr_images_on_text_pages": True,
    "rerank_max_passage_chars": 100,
}


def _chunk(**change: Any) -> RerankedChunk:
    values: dict[str, Any] = {
        "point_id": "p",
        "filename": "a.pdf",
        "page": 5,
        "section": "S",
        "chunk_id": "c",
        "text": "centre",
        "retrieval_score": 1.0,
        "rerank_score": 0.9,
    }
    return RerankedChunk(**{**values, **change})


def test_every_option_is_off_by_default() -> None:
    settings = make_test_settings()
    for name in OPTIONS:
        if name == "rerank_max_passage_chars":
            continue  # on since pass 29 (owner-approved, measured)
        assert not getattr(settings, name), name
    assert settings.rerank_max_passage_chars == 800
    assert settings.rerank_candidates == 40


def test_only_the_options_that_change_indexed_text_stale_a_document() -> None:
    plain = chunking_fingerprint(make_test_settings())
    # What a corpus indexed before these options existed was stamped with.
    changes_text = {
        "pdf_table_rows",
        "ocr_min_confidence",
        "ocr_reading_order",
        "ocr_images_on_text_pages",
    }
    for name, value in OPTIONS.items():
        changed = chunking_fingerprint(make_test_settings(**{name: value})) != plain
        assert changed == (name in changes_text), name


def test_options_that_change_an_answer_are_part_of_its_cache_key() -> None:
    plain = answer_cache_key("q", make_test_settings(), None)
    for name in ("source_page_ranges", "source_dates_in_prompt", "rerank_max_passage_chars"):
        settings = make_test_settings(**{name: OPTIONS[name]})
        assert answer_cache_key("q", settings, None) != plain, name


def test_the_source_line_shows_pages_and_dates_only_when_given() -> None:
    assert format_context_chunk(1, _chunk()) == "[1] filename=a.pdf; page=5; section=S\ncentre"
    wide = _chunk(context_pages=(4, 6), prompt_date="2019-03")
    assert format_context_chunk(1, wide) == (
        "[1] filename=a.pdf; page=4-6; section=S; date=2019-03\ncentre"
    )


class _Repository:
    def fetch_neighbors(self, settings: Any, filename: str, ordinals: Any) -> list[Any]:
        class _Point:
            def __init__(self, ordinal: int, page: int) -> None:
                self.payload = {"chunk_ordinal": ordinal, "page": page, "text": f"text {ordinal}"}

        return [_Point(1, 4), _Point(3, 6)]


@pytest.mark.parametrize(("on", "pages"), [(False, None), (True, (4, 6))])
def test_neighbour_text_widens_the_pages_shown_when_asked(
    on: bool, pages: tuple[int, int] | None
) -> None:
    from api.context_expansion import expand_with_neighbors

    settings = make_test_settings(source_page_ranges=on)
    [expanded] = expand_with_neighbors(
        [_chunk(chunk_ordinal=2)],
        _Repository(),  # type: ignore[arg-type]
        settings,
    )
    assert "text 3" in (expanded.expanded_text or "")
    assert expanded.context_pages == pages
    # The citation still names the passage's own page.
    assert (expanded.page, expanded.page_end) == (5, None)


def test_the_reranker_reads_a_capped_passage_only_when_asked() -> None:
    seen: list[list[str]] = []

    class _Reranker:
        def score(self, query: str, documents: Sequence[str]) -> list[float]:
            seen.append(list(documents))
            return [1.0 for _ in documents]

    long = RetrievedChunk(
        point_id="p",
        filename="a.txt",
        page=1,
        section="S",
        chunk_id="c",
        text="word " * 200,
        score=1.0,
    )
    for cap in (0, 120):
        outcome = rerank_candidates_detailed(
            "q", [long], _Reranker(), make_test_settings(rerank_max_passage_chars=cap)
        )
        assert outcome.scored[0].text == long.text  # only what is scored is cut
    assert len(seen[0][0]) > 900 and len(seen[1][0]) == 120


def test_a_pdf_table_names_its_columns_on_every_row_when_asked() -> None:
    block = "| City | Meal |\n| --- | --- |\n| Paris | 60 |\n| Berlin | 55 |"
    assert pdf_parser.table_block(block, rows=False) == block
    assert pdf_parser.table_block(block, rows=True) == (
        "| City: Paris; Meal: 60 |\n| City: Berlin; Meal: 55 |"
    )
    lone = "| only | one row |"
    assert pdf_parser.table_block(lone, rows=True) == lone


def _box(text: str, left: float, top: float, score: float) -> list[Any]:
    corners = [[left, top], [left + 50, top], [left + 50, top + 10], [left, top + 10]]
    return [corners, text, score]


def test_ocr_lines_are_filtered_and_ordered_only_when_asked() -> None:
    from api.parsers.ocr_text import ocr_lines

    result = [
        _box("right", 200, 11, 0.9),
        _box("below", 0, 40, 0.95),
        _box("noise", 100, 12, 0.2),
        _box("left", 0, 10, 0.9),
    ]
    assert ocr_lines(result, make_test_settings()) == ["right", "below", "noise", "left"]
    assert ocr_lines(result, make_test_settings(ocr_min_confidence=0.5)) == [
        "right",
        "below",
        "left",
    ]
    ordered = make_test_settings(ocr_reading_order=True, ocr_min_confidence=0.5)
    assert ocr_lines(result, ordered) == ["left", "right", "below"]


@pytest.mark.parametrize("on", [False, True])
def test_a_figure_on_a_text_page_is_read_only_when_asked(
    on: bool, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(pdf_parser, "read_images", lambda images, settings, budget: "42 widgets")
    text = "Figures for the year are shown in the chart below."
    content = pdf_bytes([text], image_pages=frozenset({1}))
    settings = make_test_settings(ocr_images_on_text_pages=on)
    [section] = parse_document_bytes("chart.pdf", content, settings)
    assert text in section.text
    assert ("[Image text]\n42 widgets" in section.text) is on


def _docx_dated(
    created: datetime, modified: datetime, text: str = "The allowance is sixty euros."
) -> bytes:
    import docx

    document = docx.Document()
    document.add_paragraph(text)
    document.core_properties.created = created
    document.core_properties.modified = modified
    out = io.BytesIO()
    document.save(out)
    return out.getvalue()


def test_a_documents_own_date_is_read_from_its_properties() -> None:
    content = _docx_dated(datetime(2018, 1, 5), datetime(2019, 3, 20))
    expected = datetime(2019, 3, 20, tzinfo=UTC).timestamp()
    assert document_date("a.docx", content) == expected
    [section] = parse_document_bytes("a.docx", content, make_test_settings())
    assert section.doc_date == expected
    assert document_date("a.txt", b"no properties") is None
    assert document_date("a.docx", b"not a zip") is None
    assert document_date("a.pdf", pdf_bytes(["no date"])) is None


@pytest.mark.parametrize("on", [False, True])
def test_a_documents_date_is_filtered_on_and_shown_only_when_asked(on: bool) -> None:
    from fastapi.testclient import TestClient

    from api.dependencies import clear_dependency_caches
    from tests.routes_http.support import hermetic_app, make_settings, upload_and_wait

    clear_dependency_caches()
    settings = make_settings(source_dates_in_prompt=on)
    app = hermetic_app(settings, QdrantClient(":memory:"))
    with TestClient(app) as client:
        for name, year, text in (
            ("old.docx", 2019, "Meal allowance abroad was forty-five euros daily."),
            ("new.docx", 2025, "The hotel allowance now covers breakfast in cities."),
        ):
            when = datetime(year, 6, 1)
            job = upload_and_wait(client, name, _docx_dated(when, when, text))
            assert job["state"] == "done", job
        upload_and_wait(client, "undated.txt", b"Intro\nThe allowance is sixty euros.")

        def found(**narrow: Any) -> set[str]:
            response = client.post("/search", json={"query": "allowance", **narrow})
            assert response.status_code == 200, response.text
            return {r["filename"] for r in response.json()["results"]}

        since = datetime(2022, 1, 1, tzinfo=UTC).timestamp()
        assert found() == {"old.docx", "new.docx", "undated.txt"}
        assert found(doc_date_after=since) == {"new.docx"}
        assert found(doc_date_before=since) == {"old.docx"}
        assert (
            client.post(
                "/search", json={"query": "q", "doc_date_after": 2, "doc_date_before": 1}
            ).status_code
            == 422
        )
        asked = {"question": "allowance", "filenames": ["old.docx"]}
        answer = client.post("/questions", json=asked).json()
        trace = client.get(f"/traces/{answer['trace_id']}").json()
        prompt = trace["prompt_messages"][-1]["content"]
        assert ("; date=2019-06" in prompt) is on
        assert "date=" in prompt if on else "date=" not in prompt
    clear_dependency_caches()
    assert PassageFilter(doc_date_after=1.0) != PassageFilter()
