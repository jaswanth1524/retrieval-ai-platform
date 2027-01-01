"""An answer's own checks and citations in Chinese and Japanese."""

from __future__ import annotations

from api.citation_checks import query_spans
from api.citations import (
    attach_spans,
    backfill_citations,
    sentence_spans,
    source_citations,
    unsupported_claims,
)
from api.reranking import RerankedChunk
from api.verify import check_sentence, sentences_of
from tests.helpers.answers import bare_passage

_ZH = "这里是公司介绍。员工每年有28天年假，需要经理书面批准。办公室在北京。"


def _chunk(text: str) -> RerankedChunk:
    return RerankedChunk("a", "h.txt", 1, "", "a", text, 0.0, 0.0)


def test_chinese_sentences_are_split_and_checked() -> None:
    assert sentences_of("员工每年有28天年假。需要经理批准[1]。月亮绕着地球转。") == [
        "员工每年有28天年假。",
        "需要经理批准[1]。",
        "月亮绕着地球转。",
    ]
    passage = _chunk(_ZH)
    supported = check_sentence("员工每年有28天年假[1]。", lambda _: [passage])
    assert supported.status == "supported" and supported.quote is not None
    assert "28" in supported.quote
    differs = check_sentence("员工每年有35天年假[1]。", lambda _: [passage])
    assert differs.status == "numbers_differ" and differs.missing_numbers == ("35",)
    assert check_sentence("月亮绕着地球转动很安静。", lambda _: [passage]).status == "unsupported"


def test_english_sentences_are_checked_as_before() -> None:
    passage = _chunk("Staff take annual leave of 28 days after asking their manager.")
    assert check_sentence("Staff take 28 days of annual leave.", lambda _: [passage]).status == (
        "supported"
    )
    assert sentences_of("One claim here. Another one there.") == [
        "One claim here.",
        "Another one there.",
    ]


def test_a_chinese_sentence_keeps_its_citation_marker() -> None:
    assert sentences_of("员工每年有28天假期。[1]病假最多10天。[1, 2]「好」。下一句") == [
        "员工每年有28天假期。[1]",
        "病假最多10天。[1, 2]",
        "「好」。",
        "下一句",
    ]


def _check(sentence: str, passage: str) -> str:
    return check_sentence(sentence, lambda _: [bare_passage(passage)]).status


def test_cjk_numbers_are_read_the_same_on_both_sides() -> None:
    passage = "项目成本为1,000,000元人民币。"
    assert _check("项目成本为2,000,000元人民币。", passage) == "numbers_differ"
    assert _check("项目成本为1,000,000元人民币。", passage) == "supported"
    # Spaced in the answer, unspaced in the document, and the other way round.
    assert _check("每晚酒店费用为 3.5 万元。", "每晚酒店费用为3.5万元。") == "supported"
    assert _check("每晚酒店费用为3.5万元。", "每晚酒店费用为 3.5 万元。") == "supported"
    assert _check("员工每年有30天带薪假期。", "员工每年有28天带薪假期。") == "numbers_differ"


def test_latin_words_written_against_characters_are_words_of_their_own() -> None:
    from api.citations import _span_index, claim_words

    assert "kubernetes" in claim_words("使用Kubernetes部署服务。")
    passage = "我们使用Docker部署服务。"
    assert "docker" in _span_index(passage).words(0, len(passage))


def test_cjk_sentences_split_around_their_citations() -> None:
    assert sentences_of("员工每年有28天假期。[1] 加班需要经理批准。[2]") == [
        "员工每年有28天假期。[1]",
        "加班需要经理批准。[2]",
    ]
    assert sentences_of("他说：“报销上限为62欧元。”[1]下一句话在这里。") == [
        "他说：“报销上限为62欧元。”[1]",
        "下一句话在这里。",
    ]
    assert sentences_of("假期为28天。[1-3]加班需要批准。") == [
        "假期为28天。[1-3]",
        "加班需要批准。",
    ]


SOURCE = "新员工每年享有二十八天年假。年假必须在当年使用完毕。出差报销需要在三十天内提交收据。"


def _leave_passage(text: str) -> RerankedChunk:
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
    assert unsupported_claims(answer, [_leave_passage(SOURCE)]) == 0
    unrelated = "公司为所有员工提供免费午餐和健身房会员资格[1]。"
    assert unsupported_claims(unrelated, [_leave_passage(SOURCE)]) == 1


def test_a_chinese_citation_points_at_the_sentence_it_rests_on() -> None:
    chunks = [_leave_passage(SOURCE)]
    [cited] = attach_spans("出差报销需要在三十天内提交收据[1]。", source_citations(chunks), chunks)
    quotes = [span.quote for span in cited.spans]
    assert quotes == ["出差报销需要在三十天内提交收据。"]


def test_an_uncited_chinese_answer_gets_its_citation() -> None:
    answer = "新员工每年享有二十八天年假。"
    assert (
        backfill_citations(answer, [_leave_passage(SOURCE)]) == "新员工每年享有二十八天年假 [1]。"
    )


def test_chinese_text_splits_into_its_sentences() -> None:
    assert [SOURCE[a:b] for a, b in sentence_spans(SOURCE)] == [
        "新员工每年享有二十八天年假。",
        "年假必须在当年使用完毕。",
        "出差报销需要在三十天内提交收据。",
    ]


def test_chinese_and_japanese_searches_are_highlighted() -> None:
    text = "公司成立于十年前。远程工作政策规定每周两天。"
    (span,) = query_spans("远程工作政策", text)
    assert span.quote == "远程工作政策规定每周两天。"
