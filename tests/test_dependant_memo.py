"""The suite's shared dependency trees (tests/dependant_memo.py) never outlive a patch."""

from __future__ import annotations

from typing import Annotated, Any

import fastapi.dependencies.utils as utils
import pytest
from fastapi import Depends


def _first() -> str:
    return "first"


def _second() -> str:
    return "second"


SettingDep = Annotated[str, Depends(_first)]


def _wants_a_setting(setting: SettingDep) -> str:
    return setting


def _tree() -> Any:
    return utils.get_dependant(path="/", call=_wants_a_setting)


def test_a_tree_is_kept_until_a_name_in_it_means_something_else(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    tree = _tree()
    assert [part.call for part in tree.dependencies] == [_first]
    assert _tree() is tree

    with monkeypatch.context() as patched:
        patched.setitem(globals(), "SettingDep", Annotated[str, Depends(_second)])
        assert [part.call for part in _tree().dependencies] == [_second]
    assert [part.call for part in _tree().dependencies] == [_first]


def test_a_function_made_inside_a_test_is_never_shared() -> None:
    def local(setting: SettingDep) -> str:
        return setting

    assert utils.get_dependant(path="/", call=local) is not utils.get_dependant(
        path="/", call=local
    )
