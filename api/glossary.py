"""A word list per workspace (``GET``/``PUT /workspaces/{name}/glossary``).

People ask about "PTO" where the handbook says "annual leave": neither search leg finds
what is only worded differently, and the reranker scores a passage against the words it
is given. An entry ("PTO" means "annual leave") makes a question that uses the term
search with its meaning too, be reranked with it, and tell the model what it means. The
entries a question matches are part of its cache keys; one that matches none runs
exactly as without a list.

Apart from the workspace settings, whose PUT replaces them all: a client that doesn't
know the list would erase it. In memory, or in GLOSSARY_PATH (sqlite).
"""

from __future__ import annotations

import functools
import json
import re
import sqlite3
import unicodedata
from collections.abc import Callable, Iterable, Sequence
from contextlib import AbstractContextManager
from dataclasses import dataclass
from pathlib import Path
from threading import Lock

from api.settings import AppSettings
from api.sqlite_store import enable_wal, sqlite_transaction
from api.workspaces import workspace_of

MAX_ENTRIES = 200
MAX_TERM_CHARS = 80
MAX_MEANING_CHARS = 200

# Abbreviations that are also everyday words: an entry "IT" is meant when it is written
# so, not by every "it". Any other term matches in any letter case.
_EVERYDAY_WORDS = frozenset(
    "a all am an and any are as at be but by can do for go had has he her him his how i if "
    "in is it its may me my no nor not now of off on one or our out per she so the to too "
    "up us was we what when who why will you".split()
)
# Written without spaces between words, so a term has no word edge to look for.
_UNSPACED = r"\u3040-\u30ff\u3400-\u9fff\uf900-\ufaff\u0e00-\u0e7f"
_UNSPACED_RE = re.compile(f"[{_UNSPACED}]")


@dataclass(frozen=True)
class GlossaryEntry:
    term: str
    meaning: str


@dataclass(frozen=True)
class ExpandedQuestion:
    """A question and the entries it uses."""

    question: str
    matched: tuple[GlossaryEntry, ...] = ()
    # Where each stands in the question.
    places: tuple[tuple[int, int, GlossaryEntry], ...] = ()
    # Terms it uses and explains itself: their words are left as they are, which a cached
    # answer depends on as much as on ``matched``.
    spelled_out: tuple[GlossaryEntry, ...] = ()

    @property
    def reworded(self) -> str:
        """The question with each term's meaning in its place, as search asks it too."""

        return self._with(lambda entry: entry.meaning)

    @property
    def explained(self) -> str:
        """The question with "annual leave (PTO)" for "PTO", as the reranker reads it. The
        term stays for documents that use it: with its meaning alone, a list that pointed
        away from the documents' own words lost 5 of 50 questions, and this none."""

        return self._with(lambda entry: f"{entry.meaning} ({entry.term})")

    def _with(self, said: Callable[[GlossaryEntry], str]) -> str:
        # Side by side in one pass: a meaning put in isn't read for terms itself.
        text = self.question
        for start, end, entry in reversed(self.places):
            text = text[:start] + said(entry) + text[end:]
        return text

    @property
    def note(self) -> str:
        """The line the answering prompt has under the question ("" without a match)."""

        if not self.matched:
            return ""
        meanings = "; ".join(f'"{entry.term}" means {entry.meaning}' for entry in self.matched)
        return f"(In these documents, {meanings}.)"


@functools.lru_cache(maxsize=4096)
def _pattern(term: str) -> re.Pattern[str]:
    words = r"\s+".join(re.escape(word) for word in term.split())
    before = "" if _UNSPACED_RE.match(term[0]) or not term[0].isalnum() else r"(?<!\w)"
    after = "" if _UNSPACED_RE.match(term[-1]) or not term[-1].isalnum() else r"(?!\w)"
    exact = term.casefold() in _EVERYDAY_WORDS
    return re.compile(f"{before}{words}{after}", 0 if exact else re.IGNORECASE)


def expand_terms(question: str, entries: Iterable[GlossaryEntry]) -> ExpandedQuestion:
    """``question`` with the entries whose term it uses, as whole words. A longer term
    goes before one inside it ("PTO bank" before "PTO"); one whose meaning the question
    spells out already is left out, and still keeps the shorter one out of its words."""

    as_typed, question = question, _composed(question)
    taken: list[tuple[int, int]] = []
    places: list[tuple[int, int, GlossaryEntry]] = []
    spelled_out: list[GlossaryEntry] = []
    for entry in sorted(entries, key=lambda each: -len(each.term)):
        spans = [
            match.span()
            for match in _pattern(entry.term).finditer(question)
            if all(match.end() <= start or match.start() >= end for start, end in taken)
        ]
        if not spans:
            continue
        taken.extend(spans)
        if _pattern(entry.meaning).search(question):
            spelled_out.append(entry)
        else:
            places.extend((start, end, entry) for start, end in spans)
    places.sort(key=lambda each: each[0])  # in the question's order
    matched = tuple(dict.fromkeys(entry for _, _, entry in places))
    return ExpandedQuestion(
        question if matched else as_typed, matched, tuple(places), tuple(spelled_out)
    )


def _composed(text: str) -> str:
    """``text`` with "é" as one character: some programs write it as two, "e" and an
    accent, which looks the same and matched nothing."""

    return unicodedata.normalize("NFC", text)


def clean_entries(pairs: Iterable[tuple[str, str]]) -> list[GlossaryEntry]:
    """Each pair on one line, blanks left out; ``ValueError`` for a term given twice,
    one too long, or too many."""

    entries: list[GlossaryEntry] = []
    seen: set[str] = set()
    for raw_term, raw_meaning in pairs:
        term, meaning = (_composed(" ".join(each.split())) for each in (raw_term, raw_meaning))
        if not term and not meaning:
            continue
        if not term or not meaning:
            raise ValueError(f"'{term or meaning}' needs both a term and its meaning.")
        if len(term) > MAX_TERM_CHARS or len(meaning) > MAX_MEANING_CHARS:
            raise ValueError(
                f"'{term[:40]}' is too long (a term has at most {MAX_TERM_CHARS} characters, "
                f"a meaning {MAX_MEANING_CHARS})."
            )
        if term.casefold() in seen:
            raise ValueError(f"'{term}' is listed twice.")
        seen.add(term.casefold())
        entries.append(GlossaryEntry(term, meaning))
    if len(entries) > MAX_ENTRIES:
        raise ValueError(f"A word list has at most {MAX_ENTRIES} entries.")
    return entries


class GlossaryStore:
    """Each workspace's entries ("" = the default workspace), read from memory; with a
    path, written through to sqlite and loaded from it on start."""

    def __init__(self, path: str = "") -> None:
        self._path = path
        self._lock = Lock()
        self._entries: dict[str, tuple[GlossaryEntry, ...]] = {}
        if path:
            Path(path).parent.mkdir(parents=True, exist_ok=True)
            enable_wal(path)
            with self._connect() as conn:
                conn.execute(
                    "CREATE TABLE IF NOT EXISTS glossary ("
                    "workspace TEXT PRIMARY KEY, entries_json TEXT NOT NULL)"
                )
                for workspace, raw in conn.execute("SELECT workspace, entries_json FROM glossary"):
                    try:
                        pairs = [(str(term), str(meaning)) for term, meaning in json.loads(raw)]
                        self._entries[str(workspace)] = tuple(clean_entries(pairs))
                    except (TypeError, ValueError):
                        continue

    def _connect(self) -> AbstractContextManager[sqlite3.Connection]:
        return sqlite_transaction(self._path)

    def get(self, workspace: str) -> tuple[GlossaryEntry, ...]:
        with self._lock:
            return self._entries.get(workspace, ())

    def put(self, workspace: str, entries: Sequence[GlossaryEntry]) -> None:
        """Replace ``workspace``'s list (an empty one removes it)."""

        with self._lock:
            # The file first: a list that couldn't be saved doesn't apply until a restart.
            if self._path:
                with self._connect() as conn:
                    if entries:
                        conn.execute(
                            "INSERT OR REPLACE INTO glossary VALUES (?, ?)",
                            (workspace, json.dumps([[e.term, e.meaning] for e in entries])),
                        )
                    else:
                        conn.execute("DELETE FROM glossary WHERE workspace = ?", (workspace,))
            if entries:
                self._entries[workspace] = tuple(entries)
            else:
                self._entries.pop(workspace, None)

    def delete_workspace(self, workspace: str) -> int:
        """Forget a deleted workspace's list; how many entries went."""

        had = len(self.get(workspace))
        self.put(workspace, ())
        return had


_stores: dict[str, GlossaryStore] = {}
_stores_lock = Lock()


def glossary_store(settings: AppSettings) -> GlossaryStore:
    """The process's one store for ``settings`` (GLOSSARY_PATH): the routes change it, and
    search, prompts and cache keys read it."""

    path = str(settings.glossary_path)
    with _stores_lock:
        store = _stores.get(path)
        if store is None:
            store = _stores[path] = GlossaryStore(path)
        return store


def forget_glossary_stores() -> None:
    """Drop the stores built so far (``dependencies.clear_dependency_caches``)."""

    with _stores_lock:
        _stores.clear()


def expanded(question: str, settings: AppSettings) -> ExpandedQuestion:
    """``question`` with the entries of ``settings``' workspace it uses."""

    entries = glossary_store(settings).get(workspace_of(settings))
    return expand_terms(question, entries) if entries else ExpandedQuestion(question)
