"""Scheduled questions (SCHEDULED_QUESTIONS_ENABLED): when one is asked, and what counts as
another answer."""

from __future__ import annotations

import io
import json
import threading
from collections.abc import Callable, Iterator
from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from qdrant_client import QdrantClient

import api.main
from api.answer_compare import KeptAnswer, ask_whether_right, compare, marks
from api.citations import SourceCitation
from api.dependencies import clear_dependency_caches, get_schedule_store
from api.generation import GroundedAnswer
from api.keys import key_table
from api.llm import begin_usage, note_degraded
from api.prompting import estimate_prompt_tokens
from api.repository import DocumentMetadata
from api.request_guard import is_guarded_path, needs_full_key
from api.reranking import RerankedChunk
from api.scheduled_questions import (
    RETRY_SECONDS,
    AskedWorkspace,
    Schedule,
    ScheduledQuestions,
    ScheduleLimitError,
    ScheduleStore,
)
from api.startup import loops
from api.storage import enabled_store_directories
from api.verify import VerifyAbandoned
from cli.__main__ import main
from cli.client import DocragClient
from tests.factories import make_test_settings
from tests.routes_http.support import hermetic_app, make_settings

HOUR = 3600.0
NOTICE = "The notice period is 30 days [1]."


class Clock:
    def __init__(self) -> None:
        self.now = 1_000_000.0

    def __call__(self) -> float:
        self.now += 0.001
        return self.now


class World:
    """A workspace's documents (one passage each), and what the model says of them."""

    def __init__(self, tmp_path: Path, **settings: Any) -> None:
        self.clock = Clock()
        self.store = ScheduleStore(
            str(tmp_path / "schedules.db"), max_per_workspace=3, clock=self.clock
        )
        self.documents = {"contract.md": "Either side may leave with a notice period of 30 days."}
        self.incomplete: set[str] = set()
        self.settings = make_test_settings(**settings)
        self.says: str | Exception = NOTICE
        self.status = "answered"
        self.cites = ["contract.md"]
        # What the prompt had, when more than what is cited.
        self.prompted: list[str] = []
        self.more: dict[str, Any] = {}
        self.verdict = "RIGHT"
        self.asked = 0
        self.judged = 0
        self.shown = ""
        self.degraded = False
        self.slots = 1
        self.gone = False
        self.notices: list[tuple[str, str]] = []
        self.loop = self.restarted()

    def restarted(self) -> ScheduledQuestions:
        return ScheduledQuestions(
            self.store,
            lambda name: None if self.gone else AskedWorkspace(self, self.settings, self.listing),  # type: ignore[arg-type]
            self,  # type: ignore[arg-type]
            self.take_slot,
        )

    # What a workspace holds.
    def listing(self) -> dict[str, DocumentMetadata]:
        return {
            name: DocumentMetadata(
                chunk_count=1,
                page_count=1,
                byte_size=1,
                uploaded_at=1.0,
                content_sha256=text,
                incomplete=name in self.incomplete,
            )
            for name, text in self.documents.items()
        }

    def take_slot(self) -> Any:
        if not self.slots:
            return None
        self.slots -= 1

        def release() -> None:
            self.slots += 1

        return release

    # The pipeline.
    def _chunk(self, name: str) -> RerankedChunk:
        text = self.documents[name]
        return RerankedChunk(text, name, 1, "Terms", f"{name}:{text}", text, 1.0, 1.0)

    def answer(self, question: str, *, use_cache: bool = True, **_: Any) -> GroundedAnswer:
        begin_usage()
        # A cached one comes without the passages its prompt had.
        assert not use_cache
        assert self.slots == 0, "asked without a slot"
        self.asked += 1
        if self.degraded:
            note_degraded()
        if isinstance(self.says, Exception):
            raise self.says
        sources = [
            SourceCitation(n, name, 1, "Terms", f"{name}:{self.documents[name]}", "")
            for n, name in enumerate(self.cites, 1)
        ]
        return GroundedAnswer(self.says, sources, answer_status=self.status, **self.more)

    def cited_passages(self, sources: list[SourceCitation]) -> dict[str, RerankedChunk]:
        return {source.chunk_id: self._chunk(source.filename) for source in sources}

    def prompt_passages(self) -> list[RerankedChunk]:
        return [self._chunk(name) for name in self.prompted or self.cites]

    def neighbour_texts(self, chunks: list[RerankedChunk]) -> list[str]:
        return [chunk.text for chunk in chunks]

    def passages_now_of(self, by_file: dict[str, list[str]]) -> dict[str, Any]:
        found = {}
        for name, ids in by_file.items():
            here = self._chunk(name) if name in self.documents else None
            held = {here.chunk_id: here} if here is not None and here.chunk_id in ids else {}
            found[name] = (here is not None, held)
        return found

    def retrieve(
        self,
        _: str,
        __: Any,
        *,
        filenames: list[str] | None = None,
        tags: list[str] | None = None,
        for_generation: bool,
    ) -> Any:
        chunks = [self._chunk(name) for name in filenames or self.documents]
        return type("Retrieved", (), {"context_chunks": chunks})()

    def remembered_neighbour_text(self) -> Any:
        return lambda chunk: chunk.text

    # The model, asked whether two answers say the same.
    def complete(self, messages: Any, settings: Any) -> str:
        assert self.slots == 0, "judged without a slot"
        self.judged += 1
        self.shown = messages[1]["content"].split("Text: ")[1]
        return f"VERDICT: {self.verdict}"

    # The test's own words.
    def add(self, **values: Any) -> Schedule:
        given = {"workspace": "", "question": "What is the notice period?", "every_hours": 24}
        return self.store.add(**(given | {"created_by": "key"} | values))

    def a_day_later(self) -> int:
        self.clock.now += 24 * HOUR + 1
        return self.loop.run_once()

    def only(self) -> Schedule:
        (schedule,) = self.store.of_workspace("")
        return schedule


@pytest.fixture
def world(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> World:
    world = World(tmp_path)
    monkeypatch.setattr(
        "api.scheduled_questions.notify", lambda event, text: world.notices.append((event, text))
    )
    return world


def test_the_first_answer_is_kept_and_reported_to_nobody(world: World) -> None:
    world.add()
    assert world.loop.run_once() == 0
    kept = world.only()
    assert kept.kept is not None and kept.kept.answer == NOTICE
    assert kept.kept.passages == {"contract.md": world.documents["contract.md"]}
    assert (kept.changes, kept.error, world.notices) == ((), None, [])
    assert kept.due_at == pytest.approx(world.clock.now + 24 * HOUR, abs=1)


def test_nothing_is_asked_while_no_document_changed(world: World) -> None:
    world.add()
    world.loop.run_once()
    for _ in range(3):
        world.a_day_later()
    assert world.asked == 1
    # Not after a restart either: what the documents held is on disk.
    world.loop = world.restarted()
    world.a_day_later()
    assert world.asked == 1


def test_a_changed_setting_asks_again_without_a_notice(world: World) -> None:
    world.add()
    world.loop.run_once()
    world.settings = world.settings.model_copy(update={"rerank_top_k": 3})
    world.says = "It is 45 days [1]."
    assert world.a_day_later() == 0
    assert (world.asked, world.notices) == (2, [])
    kept = world.only().kept
    assert kept is not None and kept.answer == "It is 45 days [1]."


def test_an_edited_figure_is_reported_once(world: World) -> None:
    world.add()
    world.loop.run_once()
    world.documents["contract.md"] = "Either side may leave with a notice period of 60 days."
    world.says = "The notice period is 60 days [1]."
    assert world.a_day_later() == 1
    ((event, text),) = world.notices
    assert event == "answer_changed"
    # Neither the question nor the answer goes to the webhook.
    assert "notice period" not in text and "60" not in text and "'default'" in text
    (change,) = world.only().changes
    assert (change.why, change.before, change.after) == ("other_figures", NOTICE, world.says)
    assert world.judged == 0
    world.a_day_later()
    world.documents["menu.md"] = "Soup on Monday."
    world.a_day_later()
    assert len(world.notices) == 1


def test_an_unrelated_document_changes_nothing_however_it_is_worded(world: World) -> None:
    world.add()
    world.loop.run_once()
    for n, wording in enumerate(
        (
            "You must give notice of 30 days [1].",
            "Thirty days, for either side [1].",
            "Notice: 30 days. It applies to 2 parties [1].",
        )
    ):
        world.documents[f"other-{n}.md"] = f"Lunch is at {n + 11}."
        world.says = wording
        assert world.a_day_later() == 0
    assert (world.asked, world.judged, world.notices) == (4, 0, [])


def test_a_refusal_counts_only_when_what_the_answer_said_is_gone(world: World) -> None:
    world.add()
    world.loop.run_once()
    world.documents["contract.md"] += " Lunch is free."
    world.says, world.status, world.cites = "The documents don't say.", "no_context", []
    assert world.a_day_later() == 0
    # The answer that still holds is the one to compare with.
    kept = world.only().kept
    assert kept is not None and kept.answer == NOTICE
    del world.documents["contract.md"]
    assert world.a_day_later() == 1
    assert world.only().changes[0].why == "no_longer_answered"
    assert world.a_day_later() == 0


def test_a_refusal_of_what_is_only_worded_anew_is_not_reported(world: World) -> None:
    world.add()
    world.loop.run_once()
    world.documents["contract.md"] = "Say so a month ahead, whoever wants to go."
    world.says, world.status, world.cites = "The documents don't say.", "no_context", []
    assert world.a_day_later() == 0
    assert world.judged == 1
    # What the question finds now says something else.
    world.documents["contract.md"] = "It ends at once, whoever wants to go."
    world.verdict = "WRONG"
    assert world.a_day_later() == 1
    assert world.only().changes[0].why == "no_longer_answered"


def test_an_answer_from_what_was_shown_all_along_is_no_change(world: World) -> None:
    """The model is shown the same passages and answers another way, or answers at all."""

    world.documents["travel.md"] = "A hotel costs at most 140 EUR a night."
    world.prompted = ["contract.md", "travel.md"]
    world.verdict = "WRONG"
    world.add()
    world.loop.run_once()
    # The document changes where the question doesn't look.
    listed = world.listing
    world.listing = lambda: {  # type: ignore[method-assign]
        name: replace(each, content_sha256=str(world.clock.now)) for name, each in listed().items()
    }
    world.says, world.cites = "A hotel costs at most 140 EUR [1].", ["travel.md"]
    assert world.a_day_later() == 0
    world.says, world.status, world.cites = "The documents don't say.", "no_context", []
    assert world.a_day_later() == 0
    assert (world.asked, world.judged) == (3, 0) and world.only().changes == ()


def test_a_chance_refusal_that_is_answered_later_is_no_change(world: World) -> None:
    world.prompted = ["contract.md"]
    world.says, world.status, world.cites = "The documents don't say.", "insufficient_context", []
    world.add()
    world.loop.run_once()
    world.documents["contract.md"] += " Letters go to the office."
    world.says, world.status, world.cites = NOTICE, "answered", ["contract.md"]
    # What it was shown then says so already, in the model's word: "answered now" was wrong
    # of llama3.1:8b, which named the place and went on that it couldn't tell.
    assert (world.a_day_later(), world.judged) == (0, 1)
    assert world.shown == "Either side may leave with a notice period of 30 days."
    world.says, world.status, world.cites = "The documents don't say.", "insufficient_context", []
    world.add(question="Who signs?")
    world.loop.run_once()
    world.documents["other.md"] = "The canteen opens at 12."
    world.says, world.status, world.cites = NOTICE, "answered", ["contract.md"]
    assert world.a_day_later() == 0


def test_a_refusal_of_what_was_not_there_is_answered_now(world: World) -> None:
    world.documents["contract.md"] = "Letters go to the office."
    world.prompted = ["contract.md"]
    world.says, world.status, world.cites = "The documents don't say.", "insufficient_context", []
    world.add()
    world.loop.run_once()
    world.documents["contract.md"] += " Either side may leave with a notice period of 30 days."
    world.says, world.status, world.cites = NOTICE, "answered", ["contract.md"]
    world.verdict = "WRONG"
    assert (world.a_day_later(), world.judged) == (1, 1)
    assert world.only().changes[0].why == "answered_now"


def test_another_passage_of_an_edited_document_is_no_change(world: World) -> None:
    """The answer moves to a document that was edited elsewhere; what it said before still
    stands in the passage it cited then."""

    world.documents["travel.md"] = "A hotel costs at most 140 EUR a night."
    world.add()
    world.loop.run_once()
    world.documents["travel.md"] += " Book early."
    world.says, world.cites = "A hotel costs at most 140 EUR a night [1].", ["travel.md"]
    assert world.a_day_later() == 0
    assert world.judged == 1
    assert "30 days" in world.shown and "140 EUR" in world.shown


def test_a_question_nothing_answered_is_reported_once_something_does(world: World) -> None:
    contract = world.documents.pop("contract.md")
    world.says, world.status, world.cites = "The documents don't say.", "no_context", []
    world.add()
    world.loop.run_once()
    world.documents["menu.md"] = "Soup on Monday."
    assert world.a_day_later() == 0
    world.documents["contract.md"] = contract
    world.says, world.status, world.cites = NOTICE, "answered", ["contract.md"]
    assert world.a_day_later() == 1
    assert world.only().changes[0].why == "answered_now"


def test_a_fact_without_a_figure_is_put_to_the_model(world: World) -> None:
    world.documents["contract.md"] = "Leave is approved by the line manager."
    world.says = "The line manager approves leave [1]."
    world.add()
    world.loop.run_once()
    world.documents["contract.md"] = "Leave is approved by the head of department."
    world.says = "The head of department approves leave [1]."
    world.verdict = "WRONG"
    assert world.a_day_later() == 1
    assert (world.judged, world.only().changes[0].why) == (2, "other_facts")
    # Judged the same: compared from there on, and not judged again.
    world.documents["contract.md"] = "Leave is signed off by the department head."
    world.says, world.verdict = "The department head signs off leave [1].", "RIGHT"
    assert world.a_day_later() == 0
    world.documents["menu.md"] = "Soup on Monday."
    world.a_day_later()
    assert world.judged == 3


def test_an_answer_a_passing_failure_cut_short_is_asked_again_soon(world: World) -> None:
    world.add()
    world.loop.run_once()
    world.documents["contract.md"] = "A notice period of 60 days."
    world.says, world.degraded = "It is 60", True
    assert world.a_day_later() == 0
    schedule = world.only()
    assert schedule.error and schedule.kept is not None and schedule.kept.answer == NOTICE
    # Asked again soon, and the change is found then.
    world.says, world.degraded = "It is 60 days [1].", False
    world.clock.now += RETRY_SECONDS + 1
    assert world.loop.run_once() == 1
    assert world.only().error is None


USELESS = pytest.mark.parametrize(
    ("more", "status"),
    [({"truncated": True}, "answered"), ({"prompt_cut": True}, "answered"), ({}, "uncited")],
    ids=["cut off", "prompt cut", "uncited"],
)


def _useless(world: World, more: dict[str, Any], status: str) -> None:
    world.says, world.more, world.status = "It is 60", more, status


def _useful(world: World, answer: str) -> None:
    world.says, world.more, world.status = answer, {}, "answered"


@USELESS
def test_an_answer_that_cannot_be_compared_is_not_asked_for_again(
    world: World, more: dict[str, Any], status: str
) -> None:
    world.add()
    world.loop.run_once()
    world.documents["contract.md"] = "A notice period of 60 days."
    _useless(world, more, status)
    assert world.a_day_later() == 0
    schedule = world.only()
    assert schedule.error and schedule.kept is not None and schedule.kept.answer == NOTICE
    assert schedule.due_at == pytest.approx(world.clock.now + 24 * HOUR, abs=1)
    # The same question over the same documents would be cut off again, restart or not.
    world.loop = world.restarted()
    for _ in range(3):
        assert world.a_day_later() == 0
    assert world.asked == 2 and world.only().error == schedule.error
    # Another edit asks it, and is compared with the last answer that counted.
    _useful(world, "It is 60 days [1].")
    world.documents["contract.md"] = "The notice period is 60 days."
    assert world.a_day_later() == 1
    assert world.only().error is None and world.asked == 3


@pytest.mark.parametrize(
    ("name", "value"),
    [
        ("llm_max_tokens", 2048),
        ("reasoning_token_headroom", 9000),
        ("auto_continue_max", 2),
        ("ollama_num_ctx", 32768),
        ("prompt_token_budget", 9000),
        ("citation_retry_mode", "backfill"),
        ("anthropic_model", "claude-opus-5"),
    ],
)
def test_a_setting_that_may_cure_a_useless_answer_asks_again(
    world: World, name: str, value: Any
) -> None:
    world.add()
    _useless(world, {"truncated": True}, "answered")
    world.loop.run_once()
    world.settings = world.settings.model_copy(update={name: value})
    _useful(world, NOTICE)
    world.a_day_later()
    assert world.asked == 2 and world.only().error is None


def test_a_failure_in_between_does_not_clear_what_was_wrong(world: World) -> None:
    world.add()
    world.loop.run_once()
    world.documents["contract.md"] = "A notice period of 60 days."
    _useless(world, {}, "uncited")
    world.a_day_later()
    world.gone = True
    world.a_day_later()
    world.gone = False
    world.a_day_later()
    assert world.asked == 2
    assert "can't be compared" in (world.only().error or "")


@USELESS
def test_run_now_asks_it_whatever_came_of_the_last_run(
    world: World, more: dict[str, Any], status: str
) -> None:
    world.add()
    _useless(world, more, status)
    world.loop.run_once()  # the first answer of all
    world.a_day_later()
    assert world.asked == 1
    _useful(world, NOTICE)
    world.store.make_due(world.only().id)
    world.loop.run_once()
    kept = world.only().kept
    assert (world.asked, world.only().error) == (2, None)
    assert kept is not None and kept.answer == NOTICE and world.notices == []


@USELESS
def test_a_setting_changed_around_it_is_still_no_change_of_the_documents(
    world: World, more: dict[str, Any], status: str
) -> None:
    world.add()
    world.loop.run_once()
    # Under new settings the answer is no use; then, an edit later, it is one.
    world.settings = world.settings.model_copy(update={"rerank_top_k": 3})
    _useless(world, more, status)
    world.a_day_later()
    world.a_day_later()
    assert world.asked == 2
    world.documents["other.md"] = "Lunch is at noon."
    _useful(world, "It is 30 days in writing [1].")
    assert world.a_day_later() == 0
    kept = world.only().kept
    assert kept is not None and kept.answer == "It is 30 days in writing [1]."
    # A changed setting alone asks it too.
    _useless(world, more, status)
    world.settings = world.settings.model_copy(update={"rerank_top_k": 4})
    world.a_day_later()
    world.settings = world.settings.model_copy(update={"rerank_top_k": 5})
    world.a_day_later()
    assert world.asked == 5


def test_a_model_that_is_down_is_tried_again_with_a_growing_wait(world: World) -> None:
    world.add()
    world.says = RuntimeError("secret detail")
    waits = []
    for _ in range(3):
        world.loop.run_once()
        schedule = world.only()
        waits.append(round(schedule.due_at - world.clock.now, -1))
        world.clock.now = schedule.due_at
    assert waits == [900, 1800, 3600]
    assert "secret detail" not in (world.only().error or "")
    # Never longer than the question's own interval.
    world.store.add(workspace="b", question="Q?", every_hours=1, created_by="key")
    for _ in range(5):
        world.loop.run_once()
        (hourly,) = world.store.of_workspace("b")
        world.clock.now = hourly.due_at
    assert hourly.due_at - (hourly.checked_at or 0) <= HOUR


def test_after_time_away_a_question_is_asked_once(world: World) -> None:
    world.add(every_hours=1)
    world.loop.run_once()
    world.clock.now += 50 * HOUR
    world.documents["contract.md"] += " Lunch is free."
    world.loop.run_once()
    world.loop.run_once()
    assert world.asked == 2


def test_a_document_being_written_is_not_a_change(world: World) -> None:
    world.add()
    world.loop.run_once()
    world.documents["contract.md"] = "A notice period of 60 days."
    world.incomplete = {"contract.md"}
    world.a_day_later()
    assert world.asked == 1
    world.incomplete = set()
    world.says = "It is 60 days [1]."
    assert world.a_day_later() == 1


def test_only_the_documents_a_question_is_limited_to_count(world: World) -> None:
    world.add(filenames=["contract.md"])
    world.loop.run_once()
    world.documents["menu.md"] = "Soup on Monday."
    world.a_day_later()
    assert world.asked == 1


def test_asked_for_during_a_run_it_is_asked_again(world: World) -> None:
    schedule = world.add()
    world.store.make_due(schedule.id)
    # The run that was under way ends, with the row it had read.
    world.store.save(schedule, due_at=world.clock.now + 24 * HOUR, documents_at=world.clock.now)
    assert [each.id for each in world.store.due()] == [schedule.id]
    assert world.only().documents_at is None


def test_one_deleted_during_its_run_stays_deleted(world: World) -> None:
    schedule = world.add()
    world.store.delete(schedule.id)
    world.store.save(schedule, error="x")
    assert world.store.of_workspace("") == []


def test_stopping_ends_a_wait_for_a_slot_and_blames_no_question(world: World) -> None:
    world.add()
    world.slots = 0
    world.loop.start()
    for thread in threading.enumerate():
        if thread.name == "docrag-schedules":
            world.loop.stop()
            assert not thread.is_alive()
    assert (world.asked, world.only().error) == (0, None)


@pytest.mark.parametrize("error", [VerifyAbandoned(), RuntimeError("the client is closed")])
def test_a_run_the_server_closes_under_is_no_failure(world: World, error: Exception) -> None:
    """Stopped in the middle of a run, the question read "unexpected server error" and
    waited fifteen minutes after the restart."""

    def closing(question: str, **_: Any) -> GroundedAnswer:
        world.loop.stop()
        raise error

    world.add()
    world.add(question="Who signs?")
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(world, "answer", closing)
        assert world.loop.run_once() == 0
    assert [(s.error, s.failures) for s in world.store.of_workspace("")] == [(None, 0)] * 2
    world.loop = world.restarted()
    world.loop.run_once()
    assert world.asked == 2


def test_a_workspace_that_went_away(world: World) -> None:
    world.add()
    world.gone = True
    world.loop.run_once()
    assert world.only().error == "Its workspace is gone."


def test_the_limit_is_per_workspace_and_deleting_one_leaves_the_others(world: World) -> None:
    for _ in range(3):
        world.add()
    world.add(workspace="legal")
    with pytest.raises(ScheduleLimitError):
        world.add()
    assert world.store.delete_workspace("") == 3
    assert (len(world.store.of_workspace("")), len(world.store.of_workspace("legal"))) == (0, 1)


def _kept(answer: str, text: str, status: str = "answered") -> KeptAnswer:
    return KeptAnswer(answer, status, [], {"a.md": text} if text else {}, sorted(marks([text])))


ANOTHER_ANSWER: list[tuple[tuple[str, str], tuple[str, str], bool, str | None]] = [
    # A figure that was in the passage all along and is only mentioned now.
    (("5 days [1].", "5 days, 8 abroad"), ("Also 8 [1].", "5 days, 8 abroad!"), True, None),
    # One written as a word before.
    (("Five days [1].", "five days"), ("5 days [1].", "five days. New."), True, None),
    # A figure of the model's own, in no document.
    (("5 days [1].", "5 days"), ("5 days, about 40 hours [1].", "5 days. New."), True, None),
    (("5 days [1].", "5 days"), ("6 days [1].", "6 days"), True, "other_figures"),
    (("From 9:00 [1].", "at 9:00"), ("From 9:30 [1].", "at 9:30"), True, "other_figures"),
    (("有5天假期[1]。", "有5天假期"), ("有8天假期[1]。", "有8天假期"), True, "other_figures"),
    (("A must [1].", "required"), ("It is optional [1].", "optional"), False, "other_facts"),
    (("Required [1].", "required"), ("It is mandatory [1].", "mandatory"), True, None),
    # A small word that turns it round, though the passage has one elsewhere.
    (
        ("Dogs are allowed [1].", "Dogs are allowed. Cats are not."),
        ("Dogs are not allowed [1].", "Dogs are not allowed. Cats are not."),
        False,
        "other_facts",
    ),
    (
        ("You can't park [1].", "You can't park."),
        ("You can [1].", "You can."),
        False,
        "other_facts",
    ),
    (
        ("Rauchen ist erlaubt [1].", "erlaubt"),
        ("Nicht erlaubt [1].", "nicht erlaubt"),
        False,
        "other_facts",
    ),
    # Two figures, or two names, that changed places.
    (("5 days, 8 abroad [1].", "5; 8"), ("8 days, 5 abroad [1].", "8; 5"), False, "other_facts"),
    (
        ("Ann signs [1].", "Ann signs. Bob checks."),
        ("Bob signs [1].", "Bob signs. Ann checks."),
        False,
        "other_facts",
    ),
    # "The fourth day" and "day 4": a small figure alone is for the model to judge.
    (("From the fourth day [1].", "fourth day"), ("From day 4 [1].", "day 4"), True, None),
    (
        ("From the fourth day [1].", "fourth day"),
        ("From day 3 [1].", "day 3"),
        False,
        "other_figures",
    ),
    (
        ("Ill for more than three days: a note from the fourth day [1].", "from the fourth day"),
        ("A note from day four [1].", "note: from day four"),
        True,
        None,
    ),
    # Neither word of the document's is the answer's: only the model can tell.
    (
        ("Visitors need a badge [1].", "Every visitor must wear a badge."),
        ("Visitors do not need one [1].", "Every visitor no longer has to wear a badge."),
        False,
        "other_facts",
    ),
    (
        ("They must [1].", "Visitors must."),
        ("They may [1].", "Visitors may."),
        False,
        "other_facts",
    ),
    # What both rest on reads as it did: the document changed somewhere else.
    (("Up to 45 EUR [1].", "45 EUR. By mail."), ("By mail [1].", "45 EUR. By mail."), False, None),
    # The same words, citing another passage.
    (("Same [1].", "a"), ("Same [2].", "b"), False, None),
]


@pytest.mark.parametrize(("before", "now", "same", "expected"), ANOTHER_ANSWER)
def test_what_counts_as_another_answer(
    before: tuple[str, str], now: tuple[str, str], same: bool, expected: str | None
) -> None:
    said, says = _kept(*before), _kept(*now)
    parts: dict[str, Any] = {
        "still_holds": lambda: True,
        "reread": lambda: {},
        "still_right": lambda answer, text, altered: same,
    }
    assert compare(said, says, {"a.md"}, **parts) == expected
    # Nothing the answers rest on changed: never a change.
    assert compare(said, says, {"b.md"}, **parts) is None


LONG = "Either side may leave with a notice period of 30 days."
HOTEL = "A hotel costs at most 140 EUR a night."


def test_a_figure_that_was_there_all_along_is_no_change() -> None:
    """The document was edited somewhere; the answer cites one passage more this time."""

    asked: list[tuple[str, str]] = []

    def right(answer: str, text: str, altered: object) -> bool:
        asked.append((answer, text))
        return "30 days" in answer and "30 days" in text

    before = _kept("30 days [1].", LONG)
    parts: dict[str, Any] = {"still_holds": lambda: True, "still_right": right}
    # With the passage of before, and without it.
    for now in (_kept("30 days; a hotel is 140 EUR [1].", f"{LONG}\n{HOTEL}"), _kept(HOTEL, HOTEL)):
        assert compare(before, now, {"a.md"}, reread=lambda: {"a.md": LONG}, **parts) is None
    assert [LONG in text and HOTEL in text for _, text in asked] == [True, True]
    # Its own figure gone from its own passage: no model needed.
    asked.clear()
    now = _kept("45 days [1].", LONG.replace("30", "45"))
    held = compare(before, now, {"a.md"}, reread=lambda: now.passages, **parts)
    assert held == "other_figures" and not asked


def test_a_change_needs_both_answers_wrong_by_the_other_text() -> None:
    asked = []

    def model(*right: bool) -> Callable[[str, str, object], bool]:
        asked.clear()
        return lambda answer, text, _: (asked.append((answer, text)), right[len(asked) - 1])[1]

    before, now = _kept("Ann signs [1].", "ann signs"), _kept("Bob signs [1].", "bob signs")
    for right, expected in (
        ((True,), None),
        ((False, True), None),
        ((False, False), "other_facts"),
    ):
        held = compare(
            before,
            now,
            {"a.md"},
            still_holds=lambda: True,
            reread=lambda: {},
            still_right=model(*right),
        )
        assert held == expected
        assert asked == [("Ann signs .", "bob signs"), ("Bob signs .", "ann signs")][: len(right)]


@pytest.mark.parametrize(
    ("reply", "right"),
    [
        ("Answer: a\nText: a\nVERDICT: RIGHT", True),
        ("**Verdict:** right.", True),
        ("Answer: a\nText: b\nVERDICT: WRONG", False),
        ("The verdict isn't clear: is it right?", False),
        ("", False),
    ],
)
def test_the_models_word_on_an_answer_and_a_text(reply: str, right: bool) -> None:
    class Model:
        def complete(self, messages: Any, settings: Any) -> str:
            assert settings.llm_temperature == 0
            return reply

    model: Any = Model()
    assert ask_whether_right("Q", "a", "b", model, make_test_settings()) is right


@pytest.mark.parametrize("window", [2048, 16384])
def test_a_long_text_is_cut_to_what_the_answer_is_about(window: int) -> None:
    """Past its window llama3.1:8b called every answer wrong, and at 13,000 tokens inside
    it, one that named somebody else right."""

    class Model:
        def complete(self, messages: Any, settings: Any) -> str:
            self.text = messages[1]["content"].split("Text: ")[1]
            assert estimate_prompt_tokens(messages) + settings.llm_max_tokens < window
            return "VERDICT: RIGHT"

    model: Any = Model()
    settings = make_test_settings(llm_provider="ollama", ollama_num_ctx=window)
    other = [f"The yard {n} is swept by the porter on weekdays, and locked." for n in range(1200)]
    keys = ["When moving out:", "Tenants hand their keys to Ms Okafor.", "That is at noon."]
    text = "\n".join([*other[:600], *keys, *other[600:]])
    asked = "Who gets the keys?", "The keys go to Ms Okafor."
    assert ask_whether_right(*asked, text, model, settings)
    lines = model.text.split("\n")
    at = lines.index(keys[0])
    assert lines[at : at + 3] == keys and len(lines) < 400
    # Of two that say as much, the one an edit made.
    pair = ["The keys are blue.", "The keys are red."]
    long = "\n".join([*(f"The keys are number {n}." for n in range(3000)), *pair])
    ask_whether_right("Which keys?", "The keys.", long, model, settings, marks(pair[1:]))
    assert pair[1] in model.text
    # One that fits goes as it is.
    ask_whether_right(*asked, "a\n\n b.  c", model, settings)
    assert model.text == "a\n\n b.  c"


def test_a_stored_answer_reads_back_as_it_was(world: World) -> None:
    world.add(filenames=["contract.md"], tags=["law"])
    world.loop.run_once()
    schedule = world.only()
    assert (schedule.filenames, schedule.tags) == (("contract.md",), ("law",))
    assert schedule.kept is not None and schedule.kept.sources[0]["filename"] == "contract.md"
    assert world.store.get(schedule.id, "legal") is None
    assert replace(schedule) == world.store.get(schedule.id, "")


# Over HTTP.

FULL, READ = {"X-API-Key": "full-key"}, {"X-API-Key": "read-key"}
LEGAL = {"X-API-Key": "legal-key"}


def _client(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, **overrides: Any) -> Iterator[Any]:
    clear_dependency_caches()
    keys = tmp_path / "keys.toml"
    keys.write_text(
        key_table("boss", FULL["X-API-Key"], "full", ["*"])
        + key_table("bob", READ["X-API-Key"], "read", ["default"])
        + key_table("carol", LEGAL["X-API-Key"], "full", ["legal"])
    )
    given: dict[str, Any] = {
        "scheduled_questions_enabled": True,
        "scheduled_questions_path": str(tmp_path / "schedules.db"),
        "scheduled_questions_max_per_workspace": 2,
        "workspaces_enabled": True,
        "api_keys_file": str(keys),
    }
    settings = make_settings(**(given | overrides))
    # The loop builds the real models; these tests are of the routes.
    monkeypatch.setattr(api.main, "start_scheduled_questions", lambda settings: None)
    with TestClient(hermetic_app(settings, QdrantClient(":memory:"))) as client:
        client.settings = settings  # type: ignore[attr-defined]
        yield client
    clear_dependency_caches()


@pytest.fixture
def client(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[Any]:
    yield from _client(tmp_path, monkeypatch)


def test_a_question_is_scheduled_listed_run_and_deleted(client: Any) -> None:
    body = {"question": " What is the notice period? ", "every_hours": 6, "tags": ["law"]}
    made = client.post("/schedules", json=body, headers=FULL)
    assert made.status_code == 201, made.text
    schedule = made.json()
    assert schedule["question"] == "What is the notice period?"
    assert schedule["due"] is True
    assert (schedule["created_by"], schedule["answer"], schedule["changes"]) == ("boss", None, [])
    assert client.get("/schedules", headers=READ).json()["schedules"] == [schedule]
    assert client.post(f"/schedules/{schedule['id']}/run", headers=FULL).status_code == 202
    assert client.delete(f"/schedules/{schedule['id']}", headers=FULL).status_code == 204
    assert client.delete(f"/schedules/{schedule['id']}", headers=FULL).status_code == 404
    assert client.get("/schedules", headers=READ).json() == {"schedules": []}


def test_who_may_do_what(client: Any) -> None:
    schedule = client.post("/schedules", json={"question": "Q?"}, headers=FULL).json()
    path = f"/schedules/{schedule['id']}"
    for method, url in (("POST", "/schedules"), ("POST", f"{path}/run"), ("DELETE", path)):
        assert client.request(method, url, json={"question": "Q?"}).status_code == 401
        assert client.request(method, url, json={"question": "Q?"}, headers=READ).status_code == 403
        assert needs_full_key(method, url)
    assert not needs_full_key("GET", "/schedules") and is_guarded_path("/schedules")
    # Another workspace's key sees none of it, and finds nothing by its id.
    assert client.get("/schedules", headers=LEGAL).status_code == 403
    client.post("/workspaces", json={"name": "legal"}, headers=FULL)
    legal = LEGAL | {"X-Workspace": "legal"}
    assert client.get("/schedules", headers=legal).json() == {"schedules": []}
    assert client.delete(path, headers=legal).status_code == 404


def test_deleting_a_workspace_deletes_its_scheduled_questions(client: Any) -> None:
    client.post("/workspaces", json={"name": "legal"}, headers=FULL)
    legal = FULL | {"X-Workspace": "legal"}
    assert client.post("/schedules", json={"question": "Q?"}, headers=legal).status_code == 201
    assert client.delete("/workspaces/legal", headers=FULL).status_code == 200
    store = get_schedule_store(client.settings)
    assert store is not None and store.of_workspace("legal") == []


@pytest.mark.parametrize(
    ("body", "status"),
    [
        ({"question": ""}, 422),
        ({"question": "   "}, 400),
        ({"question": "Q?", "every_hours": 0}, 422),
        ({"question": "Q?", "every_hours": 24 * 91}, 422),
        ({"question": "Q?", "filenames": []}, 422),
    ],
)
def test_a_question_that_cannot_be_scheduled(
    client: Any, body: dict[str, Any], status: int
) -> None:
    assert client.post("/schedules", json=body, headers=FULL).status_code == status


def test_past_the_limit_a_question_is_refused(client: Any) -> None:
    for _ in range(2):
        client.post("/schedules", json={"question": "Q?"}, headers=FULL)
    refused = client.post("/schedules", json={"question": "Q?"}, headers=FULL)
    assert refused.status_code == 409 and "already has 2" in refused.json()["detail"]


def test_off_by_default(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    off = make_test_settings()
    assert off.scheduled_questions_enabled is False and get_schedule_store(off) is None
    assert loops.start_scheduled_questions(off) is None
    on = make_test_settings(scheduled_questions_enabled=True)
    names = [name for name, _ in enabled_store_directories(on)]
    assert "SCHEDULED_QUESTIONS_PATH" in names
    for client in _client(tmp_path, monkeypatch, scheduled_questions_enabled=False):
        assert client.get("/schedules", headers=FULL).status_code == 404
        assert client.get("/config").json()["scheduled_questions_enabled"] is False


def _cli(client: Any, *argv: str) -> tuple[int, str]:
    out = io.StringIO()
    connected = DocragClient("http://testserver", api_key=FULL["X-API-Key"], http=client)
    return main(list(argv), client=connected, out=out), out.getvalue()


def test_the_command_line(client: Any, capsys: pytest.CaptureFixture[str]) -> None:
    client.headers.update(FULL)
    assert _cli(client, "schedules") == (0, "no scheduled questions in this workspace\n")
    code, said = _cli(client, "schedules", "add", "Who signs?", "--every", "6", "--tag", "law")
    assert code == 0 and "then every 6 h" in said
    store = get_schedule_store(client.settings)
    assert store is not None
    (schedule,) = store.of_workspace("")
    assert (schedule.question, schedule.every_hours, schedule.tags) == ("Who signs?", 6, ("law",))
    change = {"at": 1.0, "why": "other_facts", "before": "Ann signs.", "after": "Bob signs."}
    kept = {
        "answer": "Bob signs [1].",
        "answer_status": "answered",
        "sources": [
            {
                "source_number": 1,
                "filename": "a.md",
                "page": 2,
                "section": "S",
                "chunk_id": "c",
                "text": "Bob signs.",
            }
        ],
    }
    store.save(schedule, changes_json=json.dumps([change]), kept_json=json.dumps(kept))
    assert "says something else" in _cli(client, "schedules", "list")[1]
    code, shown = _cli(client, "schedules", "show", schedule.id)
    assert code == 0
    for part in ("tags: law", "A: Bob signs [1].", "[1] a.md p.2", "before: Ann", "after:  Bob"):
        assert part in shown
    assert (
        json.loads(_cli(client, "schedules", "show", schedule.id, "--json")[1])["every_hours"] == 6
    )
    assert _cli(client, "schedules", "run", schedule.id)[0] == 0
    assert _cli(client, "schedules", "show", "nothing")[0] == 1
    assert _cli(client, "schedules", "add")[0] == 2
    assert _cli(client, "schedules", "list", "--every", "3")[0] == 2
    assert _cli(client, "schedules", "add", "Who?", "--every", "0")[0] == 1
    assert _cli(client, "schedules", "delete", schedule.id) == (0, f"deleted {schedule.id}\n")
    assert store.of_workspace("") == []
    capsys.readouterr()
