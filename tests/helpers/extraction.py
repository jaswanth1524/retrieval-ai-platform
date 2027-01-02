"""The fields and passages of a small contract."""

from __future__ import annotations

from api.extraction import ExtractionField
from api.reranking import RerankedChunk

FIELDS = [ExtractionField("value", "the contract value"), ExtractionField("start_date")]


def contract_passage(number: int, text: str) -> RerankedChunk:
    return RerankedChunk(
        point_id=f"p{number}",
        filename="c.md",
        page=1,
        section="Terms",
        chunk_id=f"c{number}",
        text=text,
        retrieval_score=1.0,
        rerank_score=1.0,
    )


PASSAGES = [
    contract_passage(1, "The total value is 40,000 EUR."),
    contract_passage(2, "Work starts on 1 March 2026."),
]
