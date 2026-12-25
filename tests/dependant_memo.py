"""FastAPI's dependency trees, worked out once per run instead of per test app and request.

FastAPI 0.168 builds the trees of all ~70 included routes for each app (on its first
request), walks them again when the app starts, and with ``dependency_overrides`` set
(every test app) builds each dependency's again on every request: most of the suite's CPU.
The tree of a module-level function depends only on the arguments and on what the names in
its annotations stand for, so it is kept until one of those names is something else (a test
patching ``api.dependencies.get_app_settings`` changes what ``SettingsDep``-style
annotations evaluate to).
"""

from __future__ import annotations

import re
import threading
from types import FunctionType
from typing import Any

import fastapi.dependencies.utils as utils

_build = utils.get_dependant
_Uses = dict[tuple[int, str], tuple[dict[str, Any], str, Any]]
_built: dict[Any, tuple[Any, _Uses]] = {}
_open = threading.local()  # the uses of the trees being built on this thread
_MISSING = object()


def _names_used(call: FunctionType) -> _Uses:
    names = {
        name
        for annotation in call.__annotations__.values()
        if isinstance(annotation, str)
        for name in re.findall(r"[A-Za-z_]\w*", annotation)
    }
    scope = call.__globals__
    return {(id(scope), name): (scope, name, scope.get(name, _MISSING)) for name in names}


def get_dependant(**kwargs: Any) -> Any:
    call = kwargs["call"]
    outer: list[_Uses] = _open.__dict__.setdefault("stack", [])
    if (
        type(call) is not FunctionType
        or "<locals>" in call.__qualname__
        or hasattr(call, "__wrapped__")
    ):
        return _build(**kwargs)
    key = tuple(
        (name, tuple(value) if isinstance(value, list) else value)
        for name, value in sorted(kwargs.items())
    )
    kept = _built.get(key)
    if kept is None or not all(
        scope.get(name, _MISSING) is value for scope, name, value in kept[1].values()
    ):
        uses = _names_used(call)
        outer.append(uses)
        try:
            kept = (_build(**kwargs), uses)
        finally:
            outer.pop()
        _built[key] = kept
    if outer:
        outer[-1].update(kept[1])
    return kept[0]


def install() -> None:
    utils.get_dependant = get_dependant
