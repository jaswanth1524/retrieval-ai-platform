"""Quotes are cut at sentence ends in every alphabet, not only before A to Z."""

from __future__ import annotations

import pytest

from api.chunking import _SENTENCE_SPLIT_RE, sentence_spans
from api.citations import attach_spans, source_citations
from api.reranking import RerankedChunk


def _sentences(text: str) -> list[str]:
    return [text[start:end] for start, end in sentence_spans(text)]


@pytest.mark.parametrize(
    "sentences",
    [
        ["Отпуск длится 28 дней.", "Оплата вносится до пятого числа.", "Парковка бесплатна."],
        ["Η άδεια είναι 25 ημέρες.", "Ο χώρος στάθμευσης είναι δωρεάν!", "Τέλος."],
        [
            "Die Frist beträgt zwei Wochen.",
            "Änderungen meldet das Büro.",
            "Über Ausnahmen redet man.",
        ],
        ["Le badge est requis.", "Écrivez au service.", "À midi, le bureau ferme."],
        ["El límite es de 40 euros.", "¿Quién aprueba el viaje?", "Ángela lo aprueba."],
        ["छुट्टी 28 दिन की है।", "पार्किंग मुफ़्त है।", "भोजन शामिल नहीं है।"],
        ["ما هي مدة الإجازة؟", "الإجازة ثمانية وعشرون يوما.", "الموقف مجاني."],
        ["چھٹی اٹھائیس دن کی ہے۔", "پارکنگ مفت ہے۔"],
        ["휴가는 28일입니다.", "주차는 무료입니다."],
    ],
)
def test_text_splits_into_its_sentences(sentences: list[str]) -> None:
    assert _sentences(" ".join(sentences)) == sentences


@pytest.mark.parametrize(
    "text",
    [
        "Это решил И. И. Иванов вчера",
        "Офис на ул. Ленина открыт, т. е. Москва не нужна",
        "Frau Dr. Öztürk und Prof. Özil kommen",
        "Obst, z.\u00a0B. Äpfel",
        "Laut S. Ä. ist das so",
        "Die 2. Änderung gilt ab heute",
        "Mieszka przy ul. Łódzkiej, np. Łukasz",
        "1. Отпуск",
        "يقول د. أحمد ذلك",
    ],
)
def test_an_abbreviation_does_not_end_a_sentence(text: str) -> None:
    before = _SENTENCE_SPLIT_RE.split(text)
    assert _sentences(text) == before


def test_a_russian_quote_is_the_one_sentence_the_answer_rests_on() -> None:
    text = "Отпуск длится двадцать восемь дней. Парковка для сотрудников бесплатна. Обед с часу."
    chunk = RerankedChunk(
        point_id="p1",
        filename="правила.md",
        page=1,
        section="Правила",
        chunk_id="c1",
        text=text,
        retrieval_score=1.0,
        rerank_score=0.9,
    )
    [cited] = attach_spans(
        "Парковка для сотрудников бесплатна [1].", source_citations([chunk]), [chunk]
    )
    assert [span.quote for span in cited.spans] == ["Парковка для сотрудников бесплатна."]


def test_the_chunkers_own_rule_is_the_one_every_passage_was_cut_by() -> None:
    # Chunk text depends on it: another one needs a new CHUNKER_VERSION.
    assert _SENTENCE_SPLIT_RE.pattern == (
        r"(?<=[.!?])\s+(?=[\"'(\[]?[A-Z0-9])|(?<=[。！？])\s*|\n{2,}" + r"|\n(?=\|)"
    )
