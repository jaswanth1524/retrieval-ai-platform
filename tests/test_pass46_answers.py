"""Pass 46: questions and answers (each test fails on the code before)."""

from __future__ import annotations

from collections.abc import Iterator, Sequence
from typing import Any

import pytest
from fastapi.testclient import TestClient
from qdrant_client import QdrantClient

from api.citation_checks import query_spans, unsupported_claims, unsupported_numbers
from api.citation_markers import SourceCitation
from api.citation_refusals import answer_status, declines_to_answer
from api.continuation import _drop_restart, drop_restart
from api.dependencies import clear_dependency_caches, get_generator, get_reranker
from api.llm import reset_finish_reason
from api.prompting import clip_text
from api.reranking import RerankedChunk
from api.verify import recheck, self_check, sentences_of
from tests.routes_http.support import hermetic_app, keyed_client, upload_and_wait
from tests.test_pass17_answers import _sse_events
from tests.test_pass21_features import _DOC, _Says, route_settings

KEY = {"X-API-Key": "shared"}
LEGAL = {**KEY, "X-Workspace": "legal"}


def _chunk(text: str, number: int = 1, filename: str = "policy.md") -> RerankedChunk:
    return RerankedChunk(
        point_id=f"p{number}",
        filename=filename,
        page=1,
        section="S",
        chunk_id=f"c{number}",
        text=text,
        retrieval_score=1.0,
        rerank_score=1.0,
    )


# ---- Several workspaces (H1, H5, H6, H8) --------------------------------------------------


class _Scores:
    """A cross-encoder scoring each passage by the first word it holds of ``by``."""

    def __init__(self, by: dict[str, float]) -> None:
        self.by = by
        self.queries: list[str] = []

    def score(self, query: str, documents: Sequence[str]) -> list[float]:
        self.queries.append(query)
        return [
            next((score for word, score in self.by.items() if word in document), 0.0)
            for document in documents
        ]


@pytest.fixture
def spanning() -> Iterator[Any]:
    """Two workspaces and a scoring reranker; the default one stays empty."""

    scores = _Scores({})
    with keyed_client(
        "shared",
        {get_generator: lambda: _Says("It is so [1]."), get_reranker: lambda: scores},
        workspaces_enabled=True,
        citation_retry_enabled=False,
        followups_enabled=False,
        rerank_min_score=0.5,
        trace_enabled=True,
    ) as client:
        created = client.post("/workspaces", json={"name": "legal"}, headers=KEY)
        assert created.status_code == 201
        yield client, scores


BOTH = {"workspaces": ["default", "legal"]}


def test_an_empty_workspace_does_not_hide_the_others_closest_passages(spanning: Any) -> None:
    client, scores = spanning
    scores.by = {"NDA": -2.0}  # under the bar: only the closest passages are shown
    upload_and_wait(client, "nda.txt", b"Intro\nThe NDA lasts two years.", headers=LEGAL)

    alone = client.post("/questions", json={"question": "How long?"}, headers=LEGAL).json()
    assert [s["filename"] for s in alone["sources"]] == ["nda.txt"]

    asked = client.post("/questions", json={"question": "How long?", **BOTH}, headers=KEY).json()
    assert [s["filename"] for s in asked["sources"]] == ["nda.txt"]
    assert asked["weak_matches"] is True
    found = client.post("/search", json={"query": "How long?", **BOTH}, headers=KEY).json()
    assert [r["filename"] for r in found["results"]] == ["nda.txt"]
    assert found["weak_matches"] is True


def test_workspaces_that_all_find_nothing_are_not_called_a_weak_match(spanning: Any) -> None:
    client, _ = spanning
    found = client.post("/search", json={"query": "How long?", **BOTH}, headers=KEY).json()
    assert found["results"] == [] and found["weak_matches"] is False
    asked = client.post("/questions", json={"question": "How long?", **BOTH}, headers=KEY).json()
    assert asked["answer_status"] == "no_context" and asked["weak_matches"] is False


def test_an_archived_document_comes_second_across_workspaces_too(spanning: Any) -> None:
    client, scores = spanning
    scores.by = {"ninety": 0.9, "eighty": 0.8}
    upload_and_wait(client, "fees_archived.txt", b"Fees\nThe fee is ninety euros.", headers=LEGAL)
    upload_and_wait(client, "fees_current.txt", b"Fees\nThe fee is eighty euros.", headers=KEY)

    def order(question: str) -> list[str]:
        asked = client.post("/questions", json={"question": question, **BOTH}, headers=KEY).json()
        trace = client.get(f"/traces/{asked['trace_id']}", headers=KEY).json()
        prompt = trace["prompt_messages"]
        text = "\n".join(str(message["content"]) for message in prompt)
        return sorted(("fees_archived.txt", "fees_current.txt"), key=text.index)

    assert order("What is the fee?") == ["fees_current.txt", "fees_archived.txt"]
    # A question about the past wants the old one.
    assert order("What was the previous fee?") == ["fees_archived.txt", "fees_current.txt"]


def test_a_file_in_another_searched_workspace_is_not_called_missing(spanning: Any) -> None:
    client, scores = spanning
    scores.by = {"NDA": -2.0}
    upload_and_wait(client, "nda.txt", b"Intro\nThe NDA lasts two years.", headers=LEGAL)
    body = {"question": "How long?", "strong_matches_only": True, **BOTH}

    def status(name: str) -> str:
        asked = client.post("/questions", json={**body, "filenames": [name]}, headers=KEY)
        return str(asked.json()["answer_status"])

    assert status("nda.txt") == "no_context"
    assert status("typo.txt") == "empty_scope"


def test_a_follow_up_search_keeps_the_original_wording_in_every_workspace(
    spanning: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    from api.pipeline_core import PipelineCore

    client, _ = spanning
    upload_and_wait(client, "nda.txt", b"Intro\nThe NDA lasts two years.", headers=LEGAL)
    monkeypatch.setattr(
        PipelineCore, "retrieval_query", lambda self, query, history: "What is the NDA length?"
    )
    also: list[str | None] = []
    real = PipelineCore.retrieve

    def retrieve(self: Any, *args: Any, **kwargs: Any) -> Any:
        also.append(kwargs.get("also_search"))
        return real(self, *args, **kwargs)

    monkeypatch.setattr(PipelineCore, "retrieve", retrieve)
    history = [{"role": "user", "content": "NDA?"}, {"role": "assistant", "content": "Yes."}]
    body = {"query": "And how long does it last?", "history": history, **BOTH}
    found = client.post("/search", json=body, headers=KEY)
    assert found.json()["searched_as"] == "What is the NDA length?"
    assert also == ["And how long does it last?"] * 2


# ---- H2: refusals in other languages ------------------------------------------------------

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


# ---- H3: recheck --------------------------------------------------------------------------


def test_a_recheck_of_unchanged_sources_finds_nothing_wrong() -> None:
    now = _chunk("The current policy allows fourteen days of remote work a year.", 1)
    old = _chunk("The archived policy allowed ten days of remote work a year.", 2)
    both = "The current policy allows 14 days of remote work, the archived policy 10 days [1][2]."
    checks, _ = recheck(both, {1: [now], 2: [old]})
    assert [check.status for check in checks] == ["supported"]
    checks, _ = recheck("The documents do not mention parental leave.", {1: [now]})
    assert [check.status for check in checks] == ["no_claim"]
    # One that did change is still found.
    changed = _chunk("The archived policy allowed twelve days of remote work a year.", 2)
    checks, _ = recheck(both, {1: [now], 2: [changed]})
    assert [check.status for check in checks] == ["numbers_differ"]


# ---- H4: numbers --------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("source", "answer", "wrong"),
    [
        ("Between twenty and thirty days are given.", "Between 20 and 30 days are given [1].", 0),
        ("From fifty and one hundred euros.", "From 50 and 100 euros [1].", 0),
        ("One hundred and two hundred euros are paid.", "100 and 200 euros are paid [1].", 0),
        ("One thousand and two thousand are paid.", "1,000 and 2,000 are paid [1].", 0),
        ("One hundred and five days are given.", "105 days are given [1].", 0),
        ("One hundred and fifty thousand euros are paid.", "150,000 euros are paid [1].", 0),
        ("Two thousand twenty-one people work here.", "2021 people work here [1].", 0),
        ("Twenty five hundred people work here.", "2500 people work here [1].", 0),
        ("The office opens at 9am every day.", "The office opens at 9 am every day [1].", 0),
        ("Each account has 10GB of storage.", "Each account has 10 GB of storage [1].", 0),
        ("Each account has 1,000GB of storage.", "Each account has 1,000 GB of storage [1].", 0),
        ("Each account has 10GB of storage.", "Each account has 20 GB of storage [1].", 1),
        ("The 2nd floor has storage rooms.", "The floor has 2 storage rooms [1].", 1),
        ("Between twenty and thirty days are given.", "Between 50 days are given [1].", 1),
    ],
)
def test_numbers_are_read_as_written(source: str, answer: str, wrong: int) -> None:
    assert unsupported_numbers(answer, [_chunk(source)]) == wrong


def test_a_year_named_in_a_japanese_question_is_known() -> None:
    source = _chunk("リモートワーク規程では週に2日まで在宅勤務ができます。")
    answer = "2021 年のリモートワーク規程では週に2日まで在宅勤務ができます[1]。"
    assert unsupported_numbers(answer, [source], "2021年のリモートワーク規程は？") == 0
    assert unsupported_numbers(answer, [source], "リモートワーク規程は？") == 1


# ---- H7, H9, H10, H11 ---------------------------------------------------------------------


def test_chinese_and_japanese_searches_are_highlighted() -> None:
    text = "公司成立于十年前。远程工作政策规定每周两天。"
    (span,) = query_spans("远程工作政策", text)
    assert span.quote == "远程工作政策规定每周两天。"


def test_a_restart_goes_on_inside_a_cut_number() -> None:
    before = "The travel policy covers hotel costs of €1"
    after = "The travel policy covers hotel costs of €120 per night."
    assert _drop_restart(before, after) == ("20 per night.", True)
    # One that turns off before the end starts its own words.
    other = "The travel policy covers hotel costs of rooms only."
    assert drop_restart(before, other) == "rooms only."


def test_a_verify_refused_as_busy_is_not_charged(monkeypatch: pytest.MonkeyPatch) -> None:
    from fastapi import HTTPException

    from api.routes import search

    charged: list[int] = []
    released: list[bool] = []
    monkeypatch.setattr(search, "charge_runs", lambda request, runs, counted: charged.append(runs))

    def busy(*args: Any, **kwargs: Any) -> Any:
        raise HTTPException(status_code=429, detail="busy")

    with keyed_client("shared") as client:
        monkeypatch.setattr(search, "question_slot", busy)
        text = {"text": "Alpha is documented. Beta is too."}
        assert client.post("/questions/verify", json=text, headers=KEY).status_code == 429
        assert charged == []

        # The slot is given back when the charge is what refuses it.
        monkeypatch.setattr(search, "question_slot", lambda *a, **k: lambda: released.append(True))
        monkeypatch.setattr(search, "charge_runs", busy)
        assert client.post("/questions/verify", json=text, headers=KEY).status_code == 429
        assert released == [True]


def test_follow_up_questions_may_end_in_a_full_width_mark() -> None:
    from api.prompting import generate_followups
    from tests.factories import make_test_settings

    class Writes:
        def complete(self, messages: Any, settings: Any) -> str:
            return (
                "年假可以结转吗？\nこの休暇は繰り越せますか？\nHow many days carry over?\nNot one."
            )

    settings = make_test_settings(followup_count=5)
    found = generate_followups("年假？", "28天[1]。", [_chunk("年假28天。")], Writes(), settings)  # type: ignore[arg-type]
    assert found == ["年假可以结转吗？", "この休暇は繰り越せますか？", "How many days carry over?"]


def test_a_long_chinese_answer_is_not_cut_to_its_first_line() -> None:
    text = "年假如下：\n" + "员工每年有二十八天假期。" * 400
    assert len(clip_text(text, 1500)) == 1501
    assert clip_text("alpha beta gamma delta", 14) == "alpha beta…"


# ---- Continue after a citation added at the cut ----------------------------------------------


@pytest.mark.parametrize(
    ("rest", "whole"),
    [
        # The cut was inside the sentence: the marker isn't left in the middle of it.
        (" 28 days after asking.", "Staff take annual leave of 28 days after asking [1]."),
        # It was at the sentence's end: the marker belongs there.
        (
            "\n- Requests go to their manager.",
            "Staff take annual leave of [1]\n- Requests go to their manager.",
        ),
        ("", "Staff take annual leave of [1]"),
    ],
)
def test_continue_goes_on_from_the_model_s_words_not_a_marker_added_at_the_cut(
    rest: str, whole: str
) -> None:
    """Live with qwen2.5: "with up to" was cut, got " [1]" as the sentence's citation,
    and went on "with up to [1]5 unused days"."""

    def same(answer: Any) -> str:  # both passages of the document say it
        return str(answer).replace("[2]", "[1]")

    class CutInASentence:
        def __init__(self) -> None:
            self.asked: list[str] = []

        def complete(self, messages: Any, settings: Any) -> str:
            return "".join(self.stream(messages, settings))

        def stream(self, messages: Any, settings: Any) -> Iterator[str]:
            if messages[-1]["role"] == "assistant":
                self.asked.append(messages[-1]["content"])
                yield rest
                reset_finish_reason("stop")
            else:
                yield "Staff take annual leave of"
                reset_finish_reason("length")

    clear_dependency_caches()
    app = hermetic_app(route_settings(followups_enabled=False), QdrantClient(":memory:"))
    generator = CutInASentence()
    app.dependency_overrides[get_generator] = lambda: generator
    with TestClient(app) as client:
        upload_and_wait(client, "leave.txt", _DOC)
        first = client.post("/questions", json={"question": "How much annual leave?"}).json()
        assert first["citation_backfilled"] and same(first["answer"]).endswith("leave of [1]")
        reply = client.post("/questions/continue", json={"trace_id": first["trace_id"]})
        done = next(e for e in _sse_events(reply.text) if e["type"] == "done")

    clear_dependency_caches()
    assert generator.asked == ["Staff take annual leave of"]
    assert same(done["answer"]) == whole


@pytest.mark.parametrize("came", ["", " 28"])
def test_a_continue_that_failed_part_way_can_be_continued_without_the_added_marker(
    came: str,
) -> None:
    """What a failed Continue leaves in the trace is gone on from too."""

    class FailsOnce:
        def __init__(self) -> None:
            self.asked: list[str] = []

        def complete(self, messages: Any, settings: Any) -> str:
            return "".join(self.stream(messages, settings))

        def stream(self, messages: Any, settings: Any) -> Iterator[str]:
            if messages[-1]["role"] != "assistant":
                yield "Staff take annual leave of"
                reset_finish_reason("length")
                return
            self.asked.append(messages[-1]["content"])
            if len(self.asked) == 1:
                yield came
                raise RuntimeError("the model went away")
            yield " days after asking." if came else " 28 days after asking."
            reset_finish_reason("stop")

    clear_dependency_caches()
    app = hermetic_app(route_settings(followups_enabled=False), QdrantClient(":memory:"))
    generator = FailsOnce()
    app.dependency_overrides[get_generator] = lambda: generator
    with TestClient(app) as client:
        upload_and_wait(client, "leave.txt", _DOC)
        first = client.post("/questions", json={"question": "How much annual leave?"}).json()
        assert first["citation_backfilled"]
        failed = _sse_events(
            client.post("/questions/continue", json={"trace_id": first["trace_id"]}).text
        )
        assert failed[-1]["type"] == "error"
        left = next(e["trace_id"] for e in failed if e["type"] == "sources")
        reply = client.post("/questions/continue", json={"trace_id": left})
        done = next(e for e in _sse_events(reply.text) if e["type"] == "done")

    clear_dependency_caches()
    assert generator.asked == ["Staff take annual leave of", f"Staff take annual leave of{came}"]
    assert done["answer"].replace("[2]", "[1]") == (
        "Staff take annual leave of 28 days after asking [1]."
    )


def test_a_marker_after_the_full_stop_stays_with_its_sentence() -> None:
    assert sentences_of(
        "Staff get 25 days. [2] Next one here. [1][3]\n* A point. [2]\n* B [1]."
    ) == [
        "Staff get 25 days. [2]",
        "Next one here. [1][3]",
        "* A point. [2]",
        "* B [1].",
    ]
    assert sentences_of("A claim.\n\n[1]") == ["A claim. [1]"]
    assert sentences_of("We get 25 days. [1], [2] Next one.") == [
        "We get 25 days. [1], [2]",
        "Next one.",
    ]
    assert sentences_of("We get 25 days.[1] Next one.[2]") == [
        "We get 25 days. [1]",
        "Next one. [2]",
    ]
    # A marker a sentence is about is its own.
    assert sentences_of("One. [2] says two.\n[1] Three.") == ["One.", "[2] says two.", "[1] Three."]
    assert sentences_of("[1] Only this.") == ["[1] Only this."]


def test_the_self_check_holds_such_a_sentence_to_the_source_it_cites() -> None:
    leave = SourceCitation(1, "a.md", 1, "S", "a", "Staff get 25 days of paid leave a year.")
    lunch = SourceCitation(2, "b.md", 1, "S", "b", "The canteen serves lunch at noon.")
    wrong, right = "Staff get 25 days of paid leave. [2]", "Staff get 25 days of paid leave. [1]"
    assert [check.status for check in self_check(right, [leave, lunch])] == ["supported"]
    assert [check.status for check in self_check(wrong, [leave, lunch])] == ["unsupported"]
    # Citing a source there is none of: the sentence is flagged, not a bare "[9]".
    assert [
        (check.sentence, check.status)
        for check in self_check("Staff get 25 days of paid leave. [9]", [leave])
    ] == [("Staff get 25 days of paid leave. [9]", "unsupported")]


@pytest.mark.parametrize("space", ["", " "])
def test_a_citation_against_the_full_stop_backs_only_its_own_sentence(space: str) -> None:
    chunks = [
        _chunk("Full-time employees receive 25 days of paid leave."),
        _chunk("Office parking costs nothing for visitors."),
    ]
    answer = (
        f"Employees receive 25 days of paid leave.{space}[1] "
        f"Dogs sleep under 40 wooden bridges.{space}[2]"
    )
    assert unsupported_claims(answer, chunks) == 1
    assert unsupported_numbers(answer, chunks) == 1
