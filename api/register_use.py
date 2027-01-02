"""What a register had to say on a question, as its answer carries it.

``question_registers`` finds it; the prompt, the answer cache, the stream and the trace
read it from here. ``RegisterUse`` holds plain values only, so it goes through the answer
cache and back (``from_dict``).
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, replace
from typing import Any

from api.reranking import RerankedChunk


def _short(name: str) -> str:
    return name if len(name) <= 100 else f"{name[:80]}…{name[-19:]}"


@dataclass(frozen=True)
class RegisterUse:
    """What a register had to say on a question, for the reader: written by code, whatever
    the answer says."""

    register_id: str
    name: str
    filters: tuple[str, ...]
    # Its documents in the question's scope, and how many fit.
    documents: int
    matched: int
    # The first of those, by name: whatever the answer's own list leaves out.
    fitting: tuple[str, ...] = ()
    # Of those, the ones whose rows the answer didn't get: past the limits, or their
    # passage is no longer there.
    left_out: int = 0
    uncompared: int = 0
    # The first of them.
    uncompared_documents: tuple[str, ...] = ()
    changed: int = 0
    unread: int = 0

    @property
    def text(self) -> str:
        def count(number: int, one: str, more: str) -> str:
            return f"{number} {one if number == 1 else more}"

        said = [
            f"Register “{self.name}”: {self.matched} of "
            f"{count(self.documents, 'document fits', 'documents fit')} "
            f"{' and '.join(self.filters)}{self._named()}."
        ]
        if self.uncompared:
            named = ", ".join(map(_short, self.uncompared_documents))
            more = ", …" if self.uncompared > len(self.uncompared_documents) else ""
            said.append(
                f"{self.uncompared} couldn't be compared, with no value or an unclear "
                f"one: {named}{more}."
            )
        if self.changed:
            said.append(f"{count(self.changed, 'has', 'have')} changed since being read.")
        if self.unread:
            said.append(f"{count(self.unread, 'isn’t', 'aren’t')} read yet.")
        if self.left_out:
            said.append(
                f"{self.left_out} that {'fits' if self.left_out == 1 else 'fit'} "
                "didn't make it into the answer."
            )
        return " ".join(said)

    def _named(self) -> str:
        if not self.fitting:
            return ""
        more = self.matched - len(self.fitting)
        return f": {', '.join(map(_short, self.fitting))}" + (f" and {more} more" if more else "")

    def as_dict(self) -> dict[str, Any]:
        return {
            "register_id": self.register_id,
            "name": self.name,
            "filters": list(self.filters),
            "documents": self.documents,
            "matched": self.matched,
            "fitting": list(self.fitting),
            "left_out": self.left_out,
            "uncompared": self.uncompared,
            "uncompared_documents": list(self.uncompared_documents),
            "changed": self.changed,
            "unread": self.unread,
            "text": self.text,
        }

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> RegisterUse:
        kept = {key: value for key, value in data.items() if key != "text"}
        for name in ("filters", "fitting", "uncompared_documents"):
            kept[name] = tuple(kept[name])
        return cls(**kept)


def register_field(use: RegisterUse | None) -> dict[str, Any]:
    """An answer's ``register`` on a ``done`` frame; nothing without one."""

    return {} if use is None else {"register_use": use.as_dict()}


def register_use(data: Any) -> RegisterUse | None:
    return RegisterUse.from_dict(data) if isinstance(data, Mapping) else None


@dataclass(frozen=True)
class RegisterAnswer:
    """``use``, and the passages of the rows that fit, a row's together."""

    use: RegisterUse
    chunks: tuple[RerankedChunk, ...] = ()
    # Documents that fit, whether or not their passages are in ``chunks``.
    fitting: frozenset[str] = frozenset()

    def in_prompt(self, chunks: Sequence[RerankedChunk]) -> RegisterUse:
        """``use`` with what of the rows is really in the prompt."""

        there = {chunk.filename for chunk in chunks if chunk.register_row is not None}
        return replace(self.use, left_out=len(self.fitting - there))
