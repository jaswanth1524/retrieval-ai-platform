"""Joining a continuation to the answer it goes on from."""

from __future__ import annotations

from typing import Any

import pytest

from api.continuation import _drop_restart, continue_text, drop_restart, join_continuation
from api.dependencies import clear_dependency_caches, get_generator
from api.llm import reset_finish_reason
from tests.helpers.answers import LEAVE_DOC, answering_client, sse_events
from tests.routes_http.support import upload_and_wait


def test_a_continuation_that_repeats_the_last_words_is_joined_once() -> None:
    # gpt-5-mini, continuing by instruction (AUTO_CONTINUE_MAX, live): "… It also" went
    # on "It also states …", and "… expense policies (" went on "policies (no …".
    from api.pipeline import drop_restart, join_continuation

    def joined(before: str, after: str) -> str:
        return join_continuation(before, drop_restart(before, after))

    assert (
        joined("employees must follow it. It also", "It also states that it is reviewed.")
        == "employees must follow it. It also states that it is reviewed."
    )
    assert (
        joined("about expense policies (", "policies (no expense rules are given).")
        == "about expense policies (no expense rules are given)."
    )
    # A list item written again from its marker, a lone marker, one longer word.
    item = "- No numerical rules or per-diem amounts are present in the excerpt"
    assert joined(f"Travel\n{item}", f"{item} [1].\n\nLeave") == f"Travel\n{item} [1].\n\nLeave"
    assert (
        joined("rules [3].\n- ", "- Review cadence: yearly [1].")
        == "rules [3].\n- Review cadence: yearly [1]."
    )
    assert joined("repaired within", "within two days [4].") == "repaired within two days [4]."
    # One repeated short word is left alone: "the" may well begin the next phrase.
    assert joined("the end of the", "the policy says") == "the end of the the policy says"
    assert joined("Leave is ten", "days per year.") == "Leave is ten days per year."


def test_a_cut_inside_markdown_emphasis_keeps_the_markers_attached() -> None:
    # gpt-4o-mini, AUTO_CONTINUE_MAX live: "**Security Policy:" went on "**\n1. …", and
    # the space put between them ("**Security Policy: **") showed the asterisks as text.
    from api.pipeline import join_continuation

    assert join_continuation("**Security Policy:", "**\n1. Passwords") == (
        "**Security Policy:**\n1. Passwords"
    )
    assert join_continuation("the *default", "* class") == "the *default* class"
    assert join_continuation("run `docrag", "`.") == "run `docrag`."
    # Cut just after an opening marker: the word it opens follows it directly.
    assert join_continuation("Rules: **", "Booking**") == "Rules: **Booking**"
    assert join_continuation("1. **", "Per diem**: sixty") == "1. **Per diem**: sixty"
    # A marker that opens a new bold phrase after a word is still a new word.
    assert join_continuation("policy says", "**never** reuse") == "policy says **never** reuse"
    assert join_continuation("economy, but", "business class") == "economy, but business class"


def test_a_continuation_repeating_the_word_cut_with_its_comma_is_joined_once() -> None:
    from api.continuation import drop_restart, join_continuation

    before = "Laptops are replaced every four years [1]. Furthermore,"
    after = "Furthermore, software must only come from the portal [1]."
    joined = join_continuation(before, drop_restart(before, after))
    assert joined == (
        "Laptops are replaced every four years [1]. "
        "Furthermore, software must only come from the portal [1]."
    )
    # A short word is still kept: "… of the" then "the policy".
    assert join_continuation(
        "It is part of the", drop_restart("It is part of the", "the policy.")
    ) == ("It is part of the the policy.")


# As captured: the 40-token limit cut just after "[", and the model, asked to go on,
# started at the next item.
_CUT = (
    "1. 机票须提前14天通过指定代理预订。[1]  \n2. 默认乘坐经济舱，超过9小时的航班可以乘坐商务舱。["
)


_NEXT = "3. 海外每日餐费补贴为60欧元。[1]"


_JOINED = _CUT[:-1] + "\n" + _NEXT


def _join(before: str, after: str) -> str:
    return join_continuation(before, drop_restart(before, after))


@pytest.mark.parametrize(
    ("before", "after", "joined"),
    [
        (_CUT, _NEXT, _JOINED),
        (_CUT + "1", _NEXT, _JOINED),
        (_CUT + "1, ", _NEXT, _JOINED),
        (_CUT[:-1] + "【1", _NEXT, _JOINED),
        # Cut before the marker: the next item still starts its own line.
        (_CUT[:-1], _NEXT, _JOINED),
        (_CUT, "\n" + _NEXT, _JOINED),
        (
            "1. Book early [1].\n2. Business class is allowed over nine hours. [",
            "3. The meal allowance is sixty euros. [1]",
            "1. Book early [1].\n2. Business class is allowed over nine hours.\n"
            "3. The meal allowance is sixty euros. [1]",
        ),
        (
            "- Book early [1].\n- Fly economy [",
            "- Keep receipts [1].",
            "- Book early [1].\n- Fly economy\n- Keep receipts [1].",
        ),
        # The model finishes the marker: joined as it is.
        (_CUT, "1]  \n3. 海外", _CUT + "1]  \n3. 海外"),
        # Not the next item: a link's text, a figure, another number.
        ("2. See [", "the policy](http://x)", "2. See [the policy](http://x)"),
        ("2. It costs [", "3.5 million](http://x)", "2. It costs [3.5 million](http://x)"),
        ("Staff may see [", "1. the list", "Staff may see [1. the list"),
        # Chinese and Japanese write no space between words.
        ("5. 出差结束后", "30天内提交报销。[1]", "5. 出差结束后30天内提交报销。[1]"),
        ("補助は60", "ユーロです。", "補助は60ユーロです。"),
        ("假期为28天。[1]", "此外还有病假。", "假期为28天。[1]此外还有病假。"),
        # A clause written again from its punctuation is written once.
        (
            "规定如下。海外每日餐费补贴为",
            "海外每日餐费补贴为60欧元。",
            "规定如下。海外每日餐费补贴为60欧元。",
        ),
        (
            "需提前预订[1]。默认乘坐经济舱，",
            "默认乘坐经济舱，可乘商务舱。",
            "需提前预订[1]。默认乘坐经济舱，可乘商务舱。",
        ),
        # Too short to tell from a word doubled on purpose.
        ("请你，看看", "看看这里", "请你，看看看看这里"),
        # Korean and English keep their spaces.
        ("휴가는", "28일입니다", "휴가는 28일입니다"),
        ("Staff get", "28 days.", "Staff get 28 days."),
    ],
)
def test_a_continuation_is_joined_as_the_text_reads(before: str, after: str, joined: str) -> None:
    assert _join(before, after) == joined


def test_a_prefilled_continuation_is_joined_as_written() -> None:
    assert join_continuation(_CUT, "1]  \n3. 海外", prefilled=True) == _CUT + "1]  \n3. 海外"


class _CutAtBracket:
    """The first reply is cut just after "[", the next starts at the next item."""

    def __init__(self) -> None:
        self.calls = 0

    def complete(self, messages: Any, settings: Any) -> str:
        return "".join(self.stream(messages, settings))

    def stream(self, messages: Any, settings: Any) -> Any:
        self.calls += 1
        if self.calls == 1:
            yield "1. Staff take annual leave of 28 days after asking their manager [1].\n"
            yield "2. Staff take annual leave of 28 days. ["
            reset_finish_reason("length")
        else:
            yield "3. Staff ask their manager before annual leave [1]."
            reset_finish_reason("stop")


_WHOLE = (
    "1. Staff take annual leave of 28 days after asking their manager [1].\n"
    "2. Staff take annual leave of 28 days.\n"
    "3. Staff ask their manager before annual leave [1]."
)


@pytest.mark.parametrize("auto", [0, 1])
def test_a_stream_cut_at_a_bracket_continues_into_readable_text(auto: int) -> None:
    # OpenAI takes no prefill, so the continuation is asked for in words.
    with answering_client(
        "unused", llm_provider="openai", openai_api_key="x", auto_continue_max=auto
    ) as client:
        generator = _CutAtBracket()
        client.app.dependency_overrides[get_generator] = lambda: generator
        assert upload_and_wait(client, "leave.txt", LEAVE_DOC)["state"] == "done"
        events = sse_events(client.post("/questions/stream", json={"question": "leave?"}).text)
        done = next(e for e in events if e["type"] == "done")
        if not auto:
            assert done["truncated"]
            events = sse_events(
                client.post("/questions/continue", json={"trace_id": done["trace_id"]}).text
            )
            done = next(e for e in events if e["type"] == "done")
        else:
            # What is streamed is the new text only: nothing sent twice.
            sent = "".join(e["text"] for e in events if e["type"] == "delta")
            assert sent.count("Staff ask their manager") == 1 and sent.count("2. Staff") == 1
        assert done["answer"] == _WHOLE and not done["truncated"], done["answer"]
        trace = client.get(f"/traces/{done['trace_id']}").json()
        assert trace["answer"] == _WHOLE
    clear_dependency_caches()


def test_the_sync_route_joins_it_the_same_way() -> None:
    from api.continuation import AutoContinuing
    from tests.factories import make_test_settings

    text = AutoContinuing(_CutAtBracket(), 1).complete(
        [{"role": "user", "content": "leave?"}],
        make_test_settings(llm_provider="openai", openai_api_key="x"),
    )
    assert text == _WHOLE
    reset_finish_reason()


def test_a_continuation_that_finishes_the_cut_word_is_joined_without_a_space() -> None:
    joined, added = continue_text(
        "Costs are paid as a reimburse", "reimbursement within 30 days.", prefilled=False
    )
    assert joined == "Costs are paid as a reimbursement within 30 days."
    assert added == "ment within 30 days."
    # Two words repeated, the last one finished.
    assert continue_text(
        "Costs are paid as a reimburse", "a reimbursement within 30 days.", prefilled=False
    )[0] == ("Costs are paid as a reimbursement within 30 days.")
    # A whole word repeated keeps its space (pass 21's "within two days").
    assert continue_text("Paid within", "within two days.", prefilled=False)[0] == (
        "Paid within two days."
    )
    # A short word is not taken as a repeat ("of the" then "the policy").
    assert continue_text("It is part of the", "theory.", prefilled=False)[0] == (
        "It is part of the theory."
    )


def test_a_prefilled_continuation_is_joined_as_the_model_wrote_it() -> None:
    assert continue_text("Costs are reimburse", "ment within", prefilled=True)[0] == (
        "Costs are reimbursement within"
    )
    assert continue_text("Costs are", " paid", prefilled=True)[0] == "Costs are paid"


def test_a_restart_goes_on_inside_a_cut_number() -> None:
    before = "The travel policy covers hotel costs of €1"
    after = "The travel policy covers hotel costs of €120 per night."
    assert _drop_restart(before, after) == ("20 per night.", True)
    # One that turns off before the end starts its own words.
    other = "The travel policy covers hotel costs of rooms only."
    assert drop_restart(before, other) == "rooms only."
