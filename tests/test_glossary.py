"""A word list per workspace ("PTO" means "annual leave")."""

from __future__ import annotations

import argparse
import io
import json
import unicodedata
import zipfile
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from api.answer_cache import answer_cache_key
from api.calculation import TableFilter, TableQuery
from api.dependencies import clear_dependency_caches
from api.glossary import (
    MAX_ENTRIES,
    GlossaryEntry,
    GlossaryStore,
    clean_entries,
    expand_terms,
    expanded,
    glossary_store,
)
from api.named_rows import asks_for_column, named_rows
from api.reranking import RerankedChunk
from api.table_query import calculate
from cli.__main__ import cmd_glossary, main
from cli.client import DocragClient
from tests.factories import make_test_settings
from tests.helpers.servers import running_server, settings_client
from tests.routes_http.support import upload_and_wait, wait_until

PTO = GlossaryEntry("PTO", "annual leave")


@pytest.fixture(autouse=True)
def _fresh_stores() -> Iterator[None]:
    clear_dependency_caches()
    yield
    clear_dependency_caches()


@pytest.fixture
def client() -> Iterator[TestClient]:
    yield from settings_client(answer_cache_size=16, workspaces_enabled=True)


def test_a_term_is_matched_as_a_whole_word_in_any_letter_case() -> None:
    for question in ("How much PTO do I get?", "how much pto do i get?", "PTO?"):
        assert expand_terms(question, [PTO]).matched == (PTO,)
    for question in ("Who runs the PTOs?", "cryptographic", "What is leave?"):
        assert expand_terms(question, [PTO]).matched == ()


def test_what_search_the_reranker_and_the_model_are_asked() -> None:
    found = expand_terms("How much pto do I get?", [PTO])
    assert found.reworded == "How much annual leave do I get?"
    assert found.explained == "How much annual leave (PTO) do I get?"
    assert found.note == '(In these documents, "PTO" means annual leave.)'
    plain = expand_terms("How much leave?", [PTO])
    assert (plain.reworded, plain.explained, plain.note) == ("How much leave?",) * 2 + ("",)


def test_an_abbreviation_that_is_a_word_needs_its_own_letter_case() -> None:
    entry = GlossaryEntry("IT", "information technology")
    assert expand_terms("Where is it?", [entry]).matched == ()
    assert expand_terms("Who leads IT?", [entry]).matched == (entry,)


def test_the_longer_term_wins_and_a_meaning_spelled_out_already_adds_nothing() -> None:
    bank = GlossaryEntry("PTO bank", "leave account")
    found = expand_terms("Is my PTO  bank full, and my PTO?", [PTO, bank])
    assert found.reworded == "Is my leave account full, and my annual leave?"
    assert expand_terms("My PTO bank?", [PTO, bank]).matched == (bank,)
    assert expand_terms("Is annual leave PTO?", [PTO]).matched == ()


def test_a_meaning_is_not_read_for_terms_itself() -> None:
    entries = [GlossaryEntry("PO", "purchase order"), GlossaryEntry("order", "PO number")]
    assert expand_terms("The PO and the order", entries).reworded == (
        "The purchase order and the PO number"
    )


def test_terms_of_scripts_without_spaces_and_with_signs() -> None:
    assert expand_terms("年休は何日ですか", [GlossaryEntry("年休", "年次有給休暇")]).matched
    assert expand_terms("Do we use C++?", [GlossaryEntry("C++", "the C++ language")]).matched
    assert expand_terms("What about (R&D)?", [GlossaryEntry("R&D", "research")]).matched


def test_entries_are_cleaned_and_checked() -> None:
    assert clean_entries([(" PTO ", "annual\n leave"), ("", "")]) == [PTO]
    for bad in (
        [("PTO", "a"), ("pto", "b")],
        [("PTO", "")],
        [("x" * 81, "a")],
        [(f"t{n}", "a") for n in range(MAX_ENTRIES + 1)],
    ):
        with pytest.raises(ValueError):
            clean_entries(bad)


def test_a_list_survives_a_restart_where_it_has_a_path(tmp_path: Path) -> None:
    path = str(tmp_path / "lists" / "glossary.sqlite")
    GlossaryStore(path).put("legal", [PTO])
    reopened = GlossaryStore(path)
    assert reopened.get("legal") == (PTO,) and reopened.get("") == ()
    assert reopened.delete_workspace("legal") == 1
    assert GlossaryStore(path).get("legal") == ()


def test_only_the_entries_a_question_uses_change_its_cache_key() -> None:
    settings = make_test_settings()
    keys = [answer_cache_key(q, settings, None) for q in ("How much PTO?", "How much sand?")]
    glossary_store(settings).put("", [PTO])
    after = [answer_cache_key(q, settings, None) for q in ("How much PTO?", "How much sand?")]
    assert after[0] != keys[0] and after[1] == keys[1]


def test_each_workspace_has_its_own_list() -> None:
    settings = make_test_settings()
    glossary_store(settings).put("legal", [PTO])
    legal = settings.model_copy(
        update={"qdrant_collection": settings.qdrant_collection + "__ws_legal"}
    )
    assert expanded("PTO?", legal).matched and not expanded("PTO?", settings).matched


def _entries(*pairs: tuple[str, str]) -> dict[str, Any]:
    return {"entries": [{"term": term, "meaning": meaning} for term, meaning in pairs]}


def test_the_list_is_searched_reranked_told_to_the_model_and_traced(client: TestClient) -> None:
    assert upload_and_wait(client, "leave.md", b"# Leave\nannual leave is thirty days")["state"]
    before = client.post("/questions", json={"question": "How much PTO?"}).json()
    put = client.put("/workspaces/default/glossary", json=_entries(("PTO", "annual leave")))
    assert put.status_code == 200 and put.json()["workspace"] == "default"
    assert client.get("/workspaces/default/glossary").json() == put.json()

    body = client.post("/questions", json={"question": "How much PTO?"}).json()
    assert body["trace_id"] != before["trace_id"]  # not the answer cached without it
    trace = client.get(f"/traces/{body['trace_id']}").json()
    assert trace["glossary_terms"] == ["PTO: annual leave"]
    assert "How much annual leave?" in trace["query_variants"]
    assert '"PTO" means annual leave' in json.dumps(
        trace["prompt_messages"], ensure_ascii=False
    ).replace("\\", "")

    other = client.post("/questions", json={"question": "How much leave?"}).json()
    trace = client.get(f"/traces/{other['trace_id']}").json()
    assert trace["glossary_terms"] == [] and trace["query_variants"] == []


def test_a_bad_list_is_refused_whole(client: TestClient) -> None:
    client.put("/workspaces/default/glossary", json=_entries(("PTO", "annual leave")))
    for bad in (
        _entries(("PO", "a"), ("po", "b")),
        _entries(("", "a")),
        _entries(("  ", "a")),
        _entries(*((f"t{n}", "a") for n in range(MAX_ENTRIES + 1))),
    ):
        assert client.put("/workspaces/default/glossary", json=bad).status_code == 422
    assert len(client.get("/workspaces/default/glossary").json()["entries"]) == 1
    assert client.get("/workspaces/nope/glossary").status_code == 404


def test_deleting_a_workspace_deletes_its_list(client: TestClient) -> None:
    assert client.post("/workspaces", json={"name": "legal"}).status_code == 201
    client.put("/workspaces/legal/glossary", json=_entries(("PTO", "annual leave")))
    assert client.delete("/workspaces/legal").status_code == 200
    assert client.post("/workspaces", json={"name": "legal"}).status_code == 201
    assert client.get("/workspaces/legal/glossary").json()["entries"] == []


def test_a_migration_bundle_carries_the_lists(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    with running_server(monkeypatch, raw_document_dir=str(tmp_path / "old")) as old:
        old.put("/workspaces/default/glossary", json=_entries(("PTO", "annual leave")))
        bundle = old.get("/admin/migrate/export").content
    with zipfile.ZipFile(io.BytesIO(bundle)) as archive:
        manifest = json.loads(archive.read("manifest.json"))
        assert manifest["workspaces"][0]["glossary"] == [["PTO", "annual leave"]]
    with running_server(monkeypatch, raw_document_dir=str(tmp_path / "new")) as new:
        started = new.post("/admin/migrate/import", files={"file": ("b.zip", bundle)}).json()
        path = f"/documents/imports/{started['import_id']}"
        wait_until(lambda: new.get(path).json()["state"] not in ("queued", "running"))
        assert new.get("/workspaces/default/glossary").json()["entries"] == [
            {"term": "PTO", "meaning": "annual leave"}
        ]


def _run(client: TestClient, *argv: str) -> tuple[int, str]:
    out = io.StringIO()
    code = main(list(argv), client=DocragClient("http://testserver", http=client), out=out)
    return code, out.getvalue()


def test_a_list_in_memory_only_is_said_to_be(
    client: TestClient, capsys: pytest.CaptureFixture[str]
) -> None:
    assert client.get("/workspaces/default/glossary").json()["kept"] is False
    assert _run(client, "glossary", "set", "PTO=annual leave") == (0, "PTO = annual leave\n")
    assert "until it restarts" in capsys.readouterr().err


def test_the_command_line_lists_sets_and_imports(client: TestClient, tmp_path: Path) -> None:
    assert _run(client, "glossary", "list") == (0, "the word list is empty\n")
    assert _run(client, "glossary", "set", "PTO=annual leave", "PO=purchase order")[0] == 0
    table = tmp_path / "words.csv"
    table.write_text("Term,Meaning\npto,holiday\nWFH,working from home\n", encoding="utf-8")
    code, out = _run(client, "glossary", "import", str(table))
    assert code == 0
    assert out == "pto = holiday\nPO = purchase order\nWFH = working from home\n"
    assert _run(client, "glossary", "set", "PO=")[1] == "pto = holiday\nWFH = working from home\n"
    assert _run(client, "glossary", "import", str(table), "--replace")[1].count("\n") == 2
    assert _run(client, "glossary", "set", "nonsense")[0] == 2
    assert _run(client, "glossary", "import", str(tmp_path / "none.csv"))[0] == 2


@pytest.mark.parametrize(
    "text",
    [
        "term;meaning\nWFH;working from home, or away\n",
        "WFH\tworking from home, or away\n",
        '"WFH","working from home, or away"\n',
    ],
    ids=["semicolons", "tabs", "quoted"],
)
def test_a_list_is_imported_whatever_separates_its_columns(
    client: TestClient, tmp_path: Path, text: str
) -> None:
    """Excel writes ";" where a comma is a decimal's: the whole line was the term, and
    the import said it had no meaning."""

    table = tmp_path / "words.csv"
    table.write_text(text, encoding="utf-8")
    assert _run(client, "glossary", "import", str(table)) == (
        0,
        "WFH = working from home, or away\n",
    )


def test_a_term_with_an_equals_sign_is_set_as_it_is_listed(client: TestClient) -> None:
    """ "A=B = both" set the term "A": the web editor reads the same line as "A=B"."""

    for pair in ("A=B = both", "X=1", "TIL=time = off", "Y =2"):
        assert _run(client, "glossary", "set", pair)[0] == 0
    entries = client.get("/workspaces/default/glossary").json()["entries"]
    assert [(each["term"], each["meaning"]) for each in entries] == [
        ("A=B", "both"),
        ("X", "1"),
        ("TIL=time", "off"),
        ("Y", "2"),
    ]


def test_a_meaning_inside_another_word_is_not_spelled_out() -> None:
    entries = [GlossaryEntry("BRK", "rest")]
    assert expand_terms("How long is a BRK at the restaurant?", entries).matched == tuple(entries)
    assert expand_terms("How long is a BRK (rest)?", entries).matched == ()


def test_a_term_inside_a_longer_one_that_is_spelled_out_is_left_alone() -> None:
    entries = [GlossaryEntry("PTO bank", "leave reserve"), GlossaryEntry("PTO", "annual leave")]
    question = "Is the PTO bank, the leave reserve, paid out?"
    assert expand_terms(question, entries).matched == ()
    both = expand_terms("Is the PTO bank, the leave reserve, on top of my PTO?", entries)
    assert both.reworded == "Is the PTO bank, the leave reserve, on top of my annual leave?"
    assert both.explained.endswith("bank, the leave reserve, on top of my annual leave (PTO)?")


def test_a_cached_answer_depends_on_a_longer_term_that_is_spelled_out() -> None:
    settings = make_test_settings()
    question = "Is the PTO bank, the leave reserve, on top of my PTO?"
    keys = []
    for entries in (
        [("PTO", "annual leave")],
        [("PTO", "annual leave"), ("PTO bank", "leave reserve")],
    ):
        glossary_store(settings).put("", clean_entries(entries))
        keys.append(answer_cache_key(question, settings, None, None))
    assert keys[0] != keys[1]


@pytest.mark.parametrize(("file", "asked"), [("NFD", "NFC"), ("NFC", "NFD")])
def test_an_accent_written_as_a_character_of_its_own_is_the_same_letter(
    file: Any, asked: Any
) -> None:
    # "é" is one character, or "e" and an accent: they look the same, and matched nothing.
    def there(text: str) -> str:
        return unicodedata.normalize(file, text)

    def here(text: str) -> str:
        return unicodedata.normalize(asked, text)

    rows = there("Catégorie,Montant\nEntrée,10\nEntrée,20\nPlat,5\n").encode()
    where = (TableFilter(here("Catégorie"), "equals", here("Entrée")),)
    query = TableQuery("sum", "Montant", None, where)
    assert calculate(query, "a.csv", rows, make_test_settings()).value == "30"
    rows_of = ("Entrée", "Tarte", "Glacé")
    text = "\n".join(there(f"Plat: {name}; Prix: 4") for name in rows_of)
    chunk = RerankedChunk("p", "a.csv", 1, "Rows", "c", text, 1.0, 1.0)
    assert [row for _, row in named_rows(here("Prix de Entrée ?"), [chunk])] == [
        there("Plat: Entrée; Prix: 4")
    ]
    plates = "\n".join(there(f"Numéro: P-{n}; Âge: {n}; Prix: 4") for n in (101, 102, 103))
    chunk = RerankedChunk("p", "a.csv", 1, "Rows", "c", plates, 1.0, 1.0)
    named = named_rows(here("Quel âge a P-102 ?"), [chunk])
    assert len(named) == 1 and asks_for_column(here("Quel âge a P-102 ?"), named)
    entries = clean_entries([(there("Congés"), "annual leave")])
    question = here("How many congés do I get?")
    assert expand_terms(question, entries).reworded == "How many annual leave do I get?"
    # A question that uses no term stays as it was typed.
    assert expand_terms(here("Où est le café ?"), entries).question == here("Où est le café ?")


def test_the_cli_changes_a_term_however_its_accents_are_written(
    capsys: pytest.CaptureFixture[str],
) -> None:
    # Added beside the entry it was to change, it was refused as "listed twice".
    term = unicodedata.normalize("NFC", "Congés")
    saved: list[Any] = []

    class Client:
        workspace = None

        def glossary(self, name: str) -> list[dict[str, str]]:
            return [{"term": term, "meaning": "leave"}]

        def set_glossary(self, name: str, entries: list[dict[str, str]]) -> dict[str, Any]:
            saved.append(entries)
            return {"entries": entries, "kept": True}

    pair = f"{unicodedata.normalize('NFD', term)}=annual leave"
    args = argparse.Namespace(name=None, action="set", values=[pair], replace=False, json=False)
    assert cmd_glossary(Client(), args, io.StringIO()) == 0  # type: ignore[arg-type]
    assert [entry["meaning"] for entry in saved[0]] == ["annual leave"]
