"""CHUNKER_VERSION 10: no passage is a repeat of the end of the one before it."""

from __future__ import annotations

import itertools
import random

import pytest

from api.chunking import _Unit, _window_units
from api.documents import CHUNKER_VERSION


def _units(*tokens: int) -> list[_Unit]:
    return [_Unit(text=f"u{n}", tokens=size, page=1, section="s") for n, size in enumerate(tokens)]


def _texts(windows: list[list[_Unit]]) -> list[list[str]]:
    return [[unit.text for unit in window] for window in windows]


def test_the_chunker_version_is_at_least_10() -> None:
    assert CHUNKER_VERSION >= 10


def test_an_overlap_the_next_unit_does_not_fit_beside_is_held_once() -> None:
    # Was [u0 u1], [u1], [u2]: the second passage only repeated the first one's end.
    assert _texts(_window_units(_units(60, 20, 90), 100, 25)) == [["u0"], ["u1"], ["u2"]]
    # An overlap that fits is still in both.
    assert _texts(_window_units(_units(60, 20, 70), 100, 25)) == [["u0", "u1"], ["u1", "u2"]]


def test_a_window_that_would_become_a_repeat_itself_is_not_shortened() -> None:
    # [u1 u2] without u2 would repeat [u0 u1]'s end; u2 isn't carried on instead.
    assert _texts(_window_units(_units(60, 20, 20, 90), 80, 40)) == [
        ["u0", "u1"],
        ["u1", "u2"],
        ["u3"],
    ]


@pytest.mark.parametrize("seed", range(20))
def test_no_passage_is_inside_its_neighbour_and_no_text_is_lost(seed: int) -> None:
    rng = random.Random(seed)
    for _ in range(100):
        units = _units(*(rng.randint(1, 130) for _ in range(rng.randint(1, 30))))
        budget = rng.randint(20, 120)
        windows = _window_units(units, budget, rng.randint(0, budget // 2))
        texts = _texts(windows)
        for before, after in itertools.pairwise(texts):
            assert not set(after) <= set(before)
            assert not set(before) <= set(after)
        assert {text for window in texts for text in window} == {unit.text for unit in units}
        for window in windows:
            assert len(window) == 1 or sum(unit.tokens for unit in window) <= budget
