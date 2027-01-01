"""One question parses a spreadsheet once: its tables are kept for a moment, by content."""

from __future__ import annotations

import threading
from concurrent.futures import ThreadPoolExecutor
from functools import partial
from pathlib import Path
from typing import Any

import pytest

from api import table_query, tables_kept
from api.calculation import TableQuery
from api.documents import DocumentParseError
from api.table_query import TableQueryError, calculate_over, describe_over
from api.tables_kept import KeptTables, over_tables
from tests.factories import make_test_settings
from tests.helpers.calculations import SALES, PlanningGenerator, ask_about_sales, asking
from tests.routes_http.support import upload_and_wait

SUM = partial(calculate_over, TableQuery("sum", "Q1"))


@pytest.fixture(autouse=True)
def parses(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """The files parsed for their tables (in this process: PARSE_TIMEOUT_SECONDS=0)."""

    tables_kept.forget_tables()
    seen: list[str] = []
    real = table_query.parse_document_bytes

    def parse(filename: str, content: bytes, settings: Any) -> Any:
        seen.append(filename)
        return real(filename, content, settings)

    monkeypatch.setattr(table_query, "parse_document_bytes", parse)
    return seen


def test_a_question_parses_its_sheet_once(tmp_path: Path, parses: list[str]) -> None:
    with asking(tmp_path, PlanningGenerator()) as client:
        assert upload_and_wait(client, "sales.csv", SALES)["state"] == "done"
        parses.clear()
        assert (
            ask_about_sales(client, use_cache=False)["sources"][0]["calculation"]["value"]
            == "1,300"
        )
        assert len(parses) == 1
        # The same file asked again, and by hand.
        ask_about_sales(client, use_cache=False)
        body = {"operation": "sum", "column": "Q1"}
        assert client.post("/documents/sales.csv/calculate", json=body).status_code == 200
        assert len(parses) == 1


def test_other_bytes_another_name_or_other_settings_are_parsed(parses: list[str]) -> None:
    settings = make_test_settings()
    assert over_tables(SUM, "s.csv", SALES, settings).value == "1,600"
    changed = SALES.replace(b"300", b"400")
    assert over_tables(SUM, "s.csv", changed, settings).value == "1,700"
    over_tables(SUM, "t.csv", SALES, settings)
    over_tables(SUM, "s.csv", SALES, settings.model_copy(update={"max_spreadsheet_cells": 70}))
    assert len(parses) == 4


def test_a_refusal_and_a_broken_file_are_the_same_the_second_time(parses: list[str]) -> None:
    settings = make_test_settings()
    wrong = partial(calculate_over, TableQuery("sum", "Nothing"))
    for _ in range(2):
        with pytest.raises(TableQueryError, match="no column 'Nothing'"):
            over_tables(wrong, "s.csv", SALES, settings)
        with pytest.raises(DocumentParseError):
            over_tables(SUM, "s.xlsx", b"not a workbook", settings)


def test_what_is_kept_is_bounded_and_short_lived() -> None:
    now = [0.0]
    kept = KeptTables(max_bytes=100, seconds=60, clock=lambda: now[0])
    for name in "abc":
        kept.put(name, b"x" * 40)
    assert [kept.get(name) is not None for name in "abc"] == [False, True, True]
    kept.get("b")
    kept.put("d", b"x" * 40)  # "c" was used least recently
    assert [kept.get(name) is not None for name in "bcd"] == [True, False, True]
    kept.put("large", b"x" * 101)
    assert kept.get("large") is None and kept.get("d") is not None
    now[0] = 61
    kept.put("e", b"x")
    assert kept.size == 1 and kept.get("d") is None


def test_many_threads_get_their_own_figures() -> None:
    settings = make_test_settings()
    files = [SALES.replace(b"300", str(300 + at).encode()) for at in range(8)]
    start = threading.Barrier(8)

    def ask(at: int) -> bool:
        start.wait(10)
        content = files[at % 8]
        for _ in range(20):
            sheets = over_tables(describe_over, "s.csv", content, settings)
            found = over_tables(SUM, "s.csv", content, settings)
            if sheets[0].rows != 4 or found.value != f"{1600 + at % 8:,}":
                return False
        return True

    with ThreadPoolExecutor(8) as pool:
        assert all(pool.map(ask, range(8)))


def test_the_parse_process_hands_its_tables_back() -> None:
    settings = make_test_settings(parse_timeout_seconds=60)
    first = over_tables(describe_over, "s.csv", SALES, settings)
    assert tables_kept.kept.size > 0
    assert first[0].rows == 4
    assert over_tables(SUM, "s.csv", SALES, settings).value == "1,600"
    with pytest.raises(TableQueryError, match="no column"):
        over_tables(partial(calculate_over, TableQuery("sum", "No")), "s.csv", SALES, settings)


def test_a_table_too_large_to_keep_is_still_worked_out(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(tables_kept, "MAX_ONE_BYTES", 10)
    assert over_tables(SUM, "s.csv", SALES, make_test_settings()).value == "1,600"
    assert tables_kept.kept.size == 0
