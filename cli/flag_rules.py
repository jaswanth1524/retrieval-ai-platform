"""Flags that do nothing beside the others given: refused, not ignored.

``ask "…" --questions file`` answered the file and never the question, ``add-url URL
--max-pages 5`` without ``--sitemap`` fetched one page, ``ask --batch ID --tag hr`` read
the whole batch: each looked as if it had worked.
"""

from __future__ import annotations

import argparse
from collections.abc import Callable
from typing import NamedTuple


class Rule(NamedTuple):
    command: str
    # Attribute names, as argparse stores them.
    flags: tuple[str, ...]
    # When they do nothing.
    unused: Callable[[argparse.Namespace], bool]
    why: str


_QUESTION = (
    *("page_min", "page_max", "section", "exclude", "exclude_chunk", "uploaded_after"),
    *("uploaded_before", "answer_format", "language", "passages_only", "strong_only"),
)


def _action_is_not(*actions: str) -> Callable[[argparse.Namespace], bool]:
    return lambda args: args.action not in actions


_ONE_REGISTER = ("show", "rename", "run", "delete")

RULES = (
    Rule(
        "ask",
        ("question", "questions", "background", "file", "tag", "provider", *_QUESTION),
        lambda a: bool(a.batch),
        "--batch reads a batch already started, with its own questions and scope",
    ),
    Rule("ask", ("question",), lambda a: bool(a.questions), "--questions asks the file's"),
    Rule("ask", ("background",), lambda a: not a.questions, "it works with --questions only"),
    Rule(
        "ask",
        ("format",),
        lambda a: bool(a.json) and a.format != "json",
        "--json already says how to print it",
    ),
    Rule(
        "add-url",
        ("max_pages", "any_host", "wait"),
        lambda a: a.archive or not a.sitemap,
        "it works with --sitemap only",
    ),
    Rule("add-url", ("name", "replace"), lambda a: a.sitemap, "--sitemap names pages itself"),
    Rule("add-url", ("keep_paths",), lambda a: not a.archive, "it works with --archive only"),
    Rule(
        "add-url",
        ("sitemap", "refresh_minutes", "replace"),
        lambda a: a.archive,
        "--archive imports a zip of documents",
    ),
    Rule(
        "search",
        ("query", "history_file"),
        lambda a: bool(a.like),
        "--like searches from a passage, not from words",
    ),
    Rule("read", ("start", "count"), lambda a: bool(a.around), "--around takes --radius"),
    Rule("read", ("radius",), lambda a: not a.around, "it works with --around only"),
    Rule(
        "jobs",
        ("recent", "failed", "limit", "cancel"),
        lambda a: bool(a.retry),
        "--retry runs one job again",
    ),
    Rule("jobs", ("recent", "failed", "limit"), lambda a: bool(a.cancel), "--cancel ends one job"),
    Rule("jobs", ("limit",), lambda a: not (a.recent or a.failed), "it needs --recent or --failed"),
    Rule("traces", ("status",), _action_is_not("list"), "it filters the list only"),
    Rule("traces", ("apply",), _action_is_not("report"), "it works with report only"),
    Rule("traces", ("labels",), lambda a: not a.apply, "it works with report --apply only"),
    Rule(
        "traces",
        ("min_score", "relative_floor"),
        _action_is_not("rerun", "what-if"),
        "it works with rerun and what-if only",
    ),
    Rule("traces", ("top_k", "recency"), _action_is_not("rerun"), "it works with rerun only"),
    Rule(
        "traces",
        ("fallback", "last", "all"),
        _action_is_not("what-if"),
        "it works with what-if only",
    ),
    Rule(
        "traces",
        ("target",),
        _action_is_not("show", "diff", "export", "rerun"),
        "this takes no trace id",
    ),
    Rule("traces", ("other",), _action_is_not("diff"), "only diff takes two traces"),
    Rule("feedback", ("source",), _action_is_not("rate"), "it works with rate only"),
    Rule("feedback", ("limit",), _action_is_not("list"), "it works with list only"),
    Rule("backup", ("output",), _action_is_not("download"), "it works with download only"),
    Rule("backup", ("sample",), _action_is_not("drill"), "it works with drill only"),
    Rule("dedupe", ("merge",), lambda a: not a.delete, "it works with --delete only"),
    Rule(
        "migrate",
        ("background", "include_shares", "include_audit", "include_chats"),
        _action_is_not("pack"),
        "it works with pack only",
    ),
    Rule("settings", ("values",), _action_is_not("set"), "get shows them all"),
    Rule("glossary", ("values", "replace"), _action_is_not("set", "import"), "list only shows it"),
    Rule(
        "registers",
        ("filter", "sort", "desc", "csv"),
        _action_is_not("show"),
        "it works with show only",
    ),
    Rule("registers", ("desc",), lambda a: not a.sort, "it works with --sort only"),
    Rule("registers", ("csv",), lambda a: a.json, "--json already says how to print it"),
    Rule("registers", ("register",), _action_is_not(*_ONE_REGISTER), "list shows them all"),
    Rule("registers", ("name",), _action_is_not("rename"), "only rename takes a new name"),
    Rule(
        "extract", ("keep_tag", "keep_all"), lambda a: not a.keep_as, "it works with --keep-as only"
    ),
    Rule("extract", ("keep_tag",), lambda a: a.keep_all, "--keep-all covers every document"),
    Rule("shares", ("mine",), _action_is_not("list"), "it works with list only"),
    Rule("shares", ("title", "question"), _action_is_not("create"), "it works with create only"),
    Rule("workspaces", ("name",), _action_is_not("create", "delete"), "list shows them all"),
)


def unused_flag(parser: argparse.ArgumentParser, args: argparse.Namespace) -> str | None:
    """What to say of the first flag given that would do nothing; None when all count."""

    commands = next(
        action for action in parser._actions if isinstance(action, argparse._SubParsersAction)
    )
    chosen = commands.choices[args.command]
    named = {action.dest: action for action in chosen._actions}
    for rule in RULES:
        if rule.command != args.command:
            continue
        for flag in rule.flags:
            action = named[flag]
            given = getattr(args, flag)
            # A default given in full ("--limit 50") can't be told from none, nor matters.
            if given == action.default or given in (None, []) or not rule.unused(args):
                continue
            shown = action.option_strings[-1] if action.option_strings else f"{given!r}"
            return f"{shown} would be ignored: {rule.why}"
    return None
