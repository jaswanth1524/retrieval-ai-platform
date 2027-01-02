"""Telling a refusal from an answer, in the canned words, a model's own and other languages."""

from __future__ import annotations

import pytest

from api.citation_refusals import answer_status, declines_to_answer
from api.citations import states_insufficiency
from api.prompting import insufficient_context_answer
from tests.test_pipeline import make_settings


def test_insufficiency_needs_the_sources_named_for_its_everyday_words() -> None:
    from api.citations import answer_status, states_insufficiency

    assert not states_insufficiency("Employees with insufficient leave can take unpaid leave.")
    assert not states_insufficiency("The form does not contain a signature field.")
    assert states_insufficiency("The provided documents do not contain enough information.")
    assert states_insufficiency("The context does not contain the refund rules.")
    assert states_insufficiency("There is insufficient information in the sources.")
    assert states_insufficiency("I cannot answer that from the documents.")
    assert states_insufficiency("Los documentos no contienen esa información.")
    assert answer_status("The form does not contain a signature field.", 0, 3) == "uncited"


@pytest.mark.parametrize(
    ("language", "start"),
    [
        ("German", "Die bereitgestellten"),
        ("français", "Les documents"),
        ("", "I do not have"),
        ("match", "I do not have"),
        ("Klingon", "I do not have"),
    ],
)
def test_the_canned_not_found_answer_is_in_the_answer_language(language: str, start: str) -> None:
    from api.prompting import insufficient_context_answer

    assert insufficient_context_answer(make_settings(answer_language=language)).startswith(start)


NEWER = ["dutch", "polish", "swedish", "japanese", "chinese", "korean", "hindi"]


@pytest.mark.parametrize("language", NEWER)
def test_the_canned_answer_in_each_newer_language_reads_as_a_decline(language: str) -> None:
    canned = insufficient_context_answer(make_settings(answer_language=language))
    assert states_insufficiency(canned), canned


@pytest.mark.parametrize(
    "answer",
    [
        "Medewerkers krijgen 28 dagen verlof per jaar [1].",
        "Pracownicy otrzymują 28 dni urlopu rocznie [1].",
        "Anställda får 28 dagars semester per år [1].",
        "従業員は年間28日の休暇を取得できます [1]。",
        "员工每年有28天假期，需要提前申请 [1]。",
        "직원은 매년 28일의 휴가를 받습니다 [1].",
        "कर्मचारियों को हर साल 28 दिन की छुट्टी मिलती है [1]।",
        "The form does not contain a signature field [1].",
    ],
)
def test_ordinary_answers_in_those_languages_are_not_declines(answer: str) -> None:
    assert not states_insufficiency(answer)


@pytest.mark.parametrize(
    "decline",
    [
        "De documenten bevatten onvoldoende informatie over dit onderwerp.",
        "文書には十分な情報がありません。",
        "根据提供的文档，无法回答这个问题。",
        "문서에 관련 정보가 부족합니다.",
    ],
)
def test_a_model_written_decline_in_those_languages_is_recognised(decline: str) -> None:
    assert states_insufficiency(decline)


_OPENING = "The provided documents do not contain enough information to determine that."


@pytest.mark.parametrize(
    ("after", "status"),
    [
        # qwen2.5 on the hard set: a refusal first, then the cited fact before a "but".
        (
            "The documents mention that a steward who covers four shifts a month pays no "
            "membership fee that month [1], but they do not provide other ways.",
            "answered",
        ),
        (
            "The documents mention that guests may not operate any powered machine [3], "
            "but they do not specify which machines.",
            "answered",
        ),
        # A topic named, nothing given: still a refusal.
        (
            "[1] mentions the location of the first aid kit, but it does not specify where "
            "the band-aid box is.",
            "insufficient_context",
        ),
        ("The context covers travel [1], but does not mention dividends.", "insufficient_context"),
        (
            "The documents mention that there is no information on it [1], but they cover "
            "employees.",
            "insufficient_context",
        ),
    ],
)
def test_a_cited_statement_after_a_refusal_is_a_partial_answer(after: str, status: str) -> None:
    from api.citations import answer_status

    assert answer_status(f"{_OPENING} {after}", 1, 3) == status
    # The refusal alone, cited, stays one.
    assert answer_status(_OPENING[:-1] + " [1].", 1, 3) == "insufficient_context"


_REFUSAL = (
    "The provided documents do not contain enough information to determine who won the "
    "1998 FIFA World Cup."
)


@pytest.mark.parametrize(
    "explanation",
    [
        # qwen2.5, live: labelled "answered", so the badge said nothing and the refusal
        # went back as history.
        "[1] and [2] are related to company policies and travel procedures, while [3] is "
        "an Excel document about procurement policies, none of which mention the 1998 "
        "FIFA World Cup winner.",
        "The sources [1][2] are only about company policies.",
        "They discuss travel and leave [1][2].",
        "Both focus on company policies [1][2].",
        "[1] covers travel and [2] covers leave, neither of which mentions sports.",
    ],
)
def test_a_refusal_that_says_what_its_sources_are_about_is_not_an_answer(
    explanation: str,
) -> None:
    from api.citations import answer_status

    assert answer_status(f"{_REFUSAL} {explanation}", 2, 3) == "insufficient_context"


@pytest.mark.parametrize(
    "answer",
    [
        "The documents do not say who books trains. They cover economy flights only [1].",
        "The documents do not name the approver. The documents related to travel set a "
        "meal allowance of sixty euros [1].",
        "The documents do not list costs. There are three options, none of which require "
        "approval [1].",
        "Three vendors are listed, none of which require a sanctions waiver [1].",
    ],
)
def test_answers_that_read_like_those_refusals_stay_answers(answer: str) -> None:
    from api.citations import answer_status

    assert answer_status(answer, 1, 3) == "answered"


REFUSALS = {
    "en": "The provided documents do not contain enough information about dividends [1].",
    "de": "Die bereitgestellten Dokumente enthalten nicht genügend Informationen dazu [1].",
    "fr": "Les documents fournis ne contiennent pas d'informations sur les dividendes [1].",
    "es": "Los documentos no contienen información sobre los dividendos [1].",
    "it": "I documenti forniti non contengono informazioni sui dividendi [1].",
    "pt": "Os documentos não contêm informações suficientes sobre os dividendos [1].",
    "nl": "De documenten bevatten niet genoeg informatie over dividenden [1].",
    "pl": "Dokumenty nie zawierają wystarczających informacji o dywidendach [1].",
    "zh": "提供的文档中没有足够的信息[1]。",
    "ja": "提供された文書には十分な情報がありません[1]。",
    "ko": "제공된 문서에는 충분한 정보가 없습니다 [1].",
    "hi": "दस्तावेज़ों में पर्याप्त जानकारी नहीं है [1]।",
}


PARTIAL = {
    "en": "The documents do not contain the dividends, but leave is 28 days [1].",
    "de": "Die Dokumente enthalten nicht die Dividenden, aber der Urlaub beträgt 28 Tage [1].",
    "fr": "Les documents ne contiennent pas les dividendes, mais les congés sont de 28 jours [1].",
    "es": "Los documentos no contienen los dividendos, pero las vacaciones son 28 días [1].",
    "it": "I documenti non contengono i dividendi, ma le ferie sono di 28 giorni [1].",
    "pt": "Os documentos não contêm informações suficientes, mas as férias são de 28 dias [1].",
    "nl": "De documenten bevatten niet genoeg informatie, maar het verlof is 28 dagen [1].",
    "zh": "文档中没有足够的信息说明股息，但年假为28天[1]。",
    "ja": "文書には配当の十分な情報がありませんが、休暇は28日です[1]。",
}


# Plain answers holding the same words for "but" and for documents.
ANSWERS = {
    "de": "Reisen müssen genehmigt werden, aber Notfälle sind ausgenommen [1].",
    "fr": "Les documents de voyage sont conservés cinq ans, mais les reçus deux ans [1].",
    "es": "Los documentos se guardan cinco años, pero los recibos dos [1].",
    "it": "I documenti si conservano cinque anni, ma le ricevute due [1].",
    "pt": "Os documentos são guardados cinco anos, mas os recibos dois [1].",
    "nl": "Documenten worden vijf jaar bewaard, maar bonnen twee jaar [1].",
    "zh": "文件保存五年，但收据保存两年[1]。",
    "ja": "文書は五年間保存されますが、領収書は二年間です[1]。",
}


@pytest.mark.parametrize(
    "answer",
    [
        "Die bereitgestellten Dokumente enthalten keine spezifischen Regeln für Hunde [1][2].",
        "Das Dokument enthält keine Angaben zu Hunden [1].",
        "Hunde werden in den Dokumenten nicht erwähnt [1].",
        "De documenten bevatten geen regels over honden [1].",
        "文档中没有提到关于狗的规定[1]。",
        "文書には犬に関する記載がありません[1]。",
    ],
)
def test_no_rules_is_a_refusal_as_not_any_rules_is(answer: str) -> None:
    assert answer_status(answer, 1, 3) == "insufficient_context"


@pytest.mark.parametrize(
    "answer",
    [
        "Die Dokumente enthalten keine Regeln für Hunde, aber Katzen sind erlaubt [1].",
        "Verträge enthalten keine Kündigungsgebühr [1].",
        "Es gibt keine Obergrenze für Homeoffice-Tage [1].",
        "De documenten bevatten geen regels over honden, maar katten mogen [1].",
        "Er geldt geen limiet [1].",
        "文档中没有提到狗，但猫是允许的[1]。",
    ],
)
def test_a_no_that_answers_stays_an_answer(answer: str) -> None:
    assert answer_status(answer, 1, 3) == "answered"


@pytest.mark.parametrize("language", REFUSALS)
def test_a_refusal_that_cites_a_source_is_a_refusal(language: str) -> None:
    assert answer_status(REFUSALS[language], 1, 3) == "insufficient_context"


@pytest.mark.parametrize("language", PARTIAL)
def test_a_refusal_followed_by_a_fact_is_an_answer(language: str) -> None:
    assert not declines_to_answer(PARTIAL[language])
    assert answer_status(PARTIAL[language], 1, 3) == "answered"


@pytest.mark.parametrize("language", ANSWERS)
def test_an_answer_with_the_same_words_stays_an_answer(language: str) -> None:
    assert answer_status(ANSWERS[language], 1, 3) == "answered"
