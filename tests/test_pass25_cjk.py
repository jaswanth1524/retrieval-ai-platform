"""Pass 25: an answer's own citation checks in Chinese and Japanese."""

from __future__ import annotations

from api.citations import (
    attach_spans,
    backfill_citations,
    sentence_spans,
    source_citations,
    unsupported_claims,
)
from api.reranking import RerankedChunk

SOURCE = "新员工每年享有二十八天年假。年假必须在当年使用完毕。出差报销需要在三十天内提交收据。"


def _chunk(text: str) -> RerankedChunk:
    return RerankedChunk(
        point_id="p1",
        filename="假期.md",
        page=1,
        section="年假",
        chunk_id="c1",
        text=text,
        retrieval_score=1.0,
        rerank_score=0.9,
    )


def test_a_chinese_sentence_the_source_states_is_supported() -> None:
    answer = "员工每年享有二十八天的年假[1]。"
    assert unsupported_claims(answer, [_chunk(SOURCE)]) == 0
    unrelated = "公司为所有员工提供免费午餐和健身房会员资格[1]。"
    assert unsupported_claims(unrelated, [_chunk(SOURCE)]) == 1


def test_a_chinese_citation_points_at_the_sentence_it_rests_on() -> None:
    chunks = [_chunk(SOURCE)]
    [cited] = attach_spans("出差报销需要在三十天内提交收据[1]。", source_citations(chunks), chunks)
    quotes = [span.quote for span in cited.spans]
    assert quotes == ["出差报销需要在三十天内提交收据。"]


def test_an_uncited_chinese_answer_gets_its_citation() -> None:
    answer = "新员工每年享有二十八天年假。"
    assert backfill_citations(answer, [_chunk(SOURCE)]) == "新员工每年享有二十八天年假 [1]。"


def test_chinese_text_splits_into_its_sentences() -> None:
    assert [SOURCE[a:b] for a, b in sentence_spans(SOURCE)] == [
        "新员工每年享有二十八天年假。",
        "年假必须在当年使用完毕。",
        "出差报销需要在三十天内提交收据。",
    ]
