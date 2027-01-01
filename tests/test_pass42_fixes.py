"""Pass 42: RERANK_PASSAGE_WINDOW (measured, off by default)."""

from __future__ import annotations

from pathlib import Path

from qdrant_client import QdrantClient

from api.ingest_service import IngestService
from api.language_check import language_warning
from api.parsers.common import DocumentSection
from api.repository import VectorRepository
from tests.factories import in_memory_qdrant, make_test_settings
from tests.helpers.second_search import (
    OneVectorEmbedder,
)

# The ingest warning for a non-English document under an English-only dense model ------


def _sections(path: str) -> list[DocumentSection]:
    text = Path(path).read_text(encoding="utf-8")
    return [DocumentSection(filename=Path(path).name, page=1, section="", text=text)]


def test_a_non_english_document_is_flagged_only_under_an_english_only_model() -> None:
    spanish = _sections("eval/corpus_multilingual/politica_de_viajes.md")
    german = _sections("eval/corpus_multilingual/urlaubsrichtlinie.md")
    english = _sections("eval/corpus_handbook/travel_policy.md")
    model = "BAAI/bge-small-en-v1.5"
    assert language_warning(spanish, model) is not None
    assert language_warning(german, model) is not None
    assert language_warning(english, model) is None
    assert language_warning(spanish, "intfloat/multilingual-e5-large") is None
    short = [DocumentSection(filename="a.md", page=1, section="", text="Hola, ¿qué tal?")]
    assert language_warning(short, model) is None


def test_the_warning_reaches_the_ingest_result() -> None:
    settings = make_test_settings(**in_memory_qdrant("language"))
    repository = VectorRepository(QdrantClient(":memory:"))
    content = Path("eval/corpus_multilingual/securite_informatique.md").read_bytes()
    outcome = IngestService(repository, OneVectorEmbedder(), settings).ingest(
        "securite.md", content
    )
    assert any("isn't English" in warning for warning in outcome.warnings)
    english = Path("eval/corpus_handbook/security_policy.md").read_bytes()
    plain = IngestService(repository, OneVectorEmbedder(), settings).ingest("security.md", english)
    assert plain.warnings == ()


def test_an_english_spreadsheet_is_not_flagged_as_another_language() -> None:
    rows = " ".join(
        f"Widget{n} Blue Large Warehouse North Shelf {n} Acme Supplies Stock" for n in range(20)
    )
    sheet = [DocumentSection(filename="inventory.xlsx", page=1, section="", text=rows)]
    assert language_warning(sheet, "BAAI/bge-small-en-v1.5") is None
    cjk = [DocumentSection(filename="j.md", page=1, section="", text="旅行規程 " * 60)]
    assert language_warning(cjk, "BAAI/bge-small-en-v1.5") is not None
