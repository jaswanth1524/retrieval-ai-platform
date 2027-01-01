"""Pass 46: questions and answers (each test fails on the code before)."""

from __future__ import annotations

from api.prompting import clip_text

# ---- Several workspaces (H1, H5, H6, H8) --------------------------------------------------


# ---- H2: refusals in other languages ------------------------------------------------------


# ---- H3: recheck --------------------------------------------------------------------------


# ---- H4: numbers --------------------------------------------------------------------------


# ---- H7, H9, H10, H11 ---------------------------------------------------------------------


def test_a_long_chinese_answer_is_not_cut_to_its_first_line() -> None:
    text = "年假如下：\n" + "员工每年有二十八天假期。" * 400
    assert len(clip_text(text, 1500)) == 1501
    assert clip_text("alpha beta gamma delta", 14) == "alpha beta…"


# ---- Continue after a citation added at the cut ----------------------------------------------
