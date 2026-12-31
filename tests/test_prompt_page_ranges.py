"""The pages a source's header names are those of the text under it."""

from __future__ import annotations

from api.prompting import fit_prompt_to_context_window, format_context_chunk
from api.reranking import RerankedChunk
from tests.factories import make_test_settings


def test_a_passage_cut_back_to_itself_names_only_its_own_page() -> None:
    chunk = RerankedChunk(
        point_id="p1",
        filename="guide.pdf",
        page=4,
        section="Leave",
        chunk_id="c1",
        text="Staff take 28 days of leave.",
        retrieval_score=1.0,
        rerank_score=1.0,
        expanded_text="Staff take 28 days of leave. " + "wide " * 600,
        context_pages=(3, 6),
    )
    assert "page=3-6" in format_context_chunk(1, chunk)
    settings = make_test_settings(prompt_token_budget=400)
    (kept,) = fit_prompt_to_context_window("Leave?", [chunk], [], settings).context_chunks
    assert "wide" not in format_context_chunk(1, kept)
    assert "page=4;" in format_context_chunk(1, kept)
