"""Write the distractor documents the production-chunking retrieval eval indexes.

At the default chunk size (448 tokens) the handbook and makerspace corpora are a few
dozen passages between them, and every question finds its document. The production
eval (``make eval-retrieval-prod``) indexes these long documents beside them — the
project's own changelog, history, settings reference and README — so the reranker
picks from a few hundred passages, as it does on a real corpus.

They are read from git at a fixed commit (``REF``), so the set never changes as the
repository's docs grow; nothing is copied into ``eval/``. Needs the full history (a
shallow clone has no such commit).

    uv run python -m eval.distractors /tmp/docrag-distractors
"""

from __future__ import annotations

import argparse
import subprocess
import sys
from collections.abc import Sequence
from pathlib import Path

# Pass 29's merge on main. Changing it changes every 448-token baseline.
REF = "50ea52f"

# Repository path -> the file name it is indexed under (distinct from any corpus file).
FILES = {
    "CHANGELOG.md": "distractor_changelog.md",
    "README.md": "distractor_readme.md",
    "docs/history/PASSES.md": "distractor_passes.md",
    "docs/settings.md": "distractor_settings.md",
}


def read_at(path: str, ref: str = REF, *, cwd: Path | None = None) -> bytes:
    """``path``'s bytes at ``ref``."""

    return subprocess.run(  # noqa: S603 - git with fixed arguments
        ["git", "show", f"{ref}:{path}"],  # noqa: S607
        capture_output=True,
        check=True,
        cwd=cwd,
    ).stdout


def write_distractors(target: Path, ref: str = REF, *, cwd: Path | None = None) -> list[Path]:
    """Write every distractor into ``target`` (created); the paths written."""

    target.mkdir(parents=True, exist_ok=True)
    written = []
    for source, name in FILES.items():
        path = target / name
        path.write_bytes(read_at(source, ref, cwd=cwd))
        written.append(path)
    return written


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("target", type=Path, help="Directory to write them into.")
    parser.add_argument("--ref", default=REF, help="Commit to read them from.")
    args = parser.parse_args(argv)
    try:
        written = write_distractors(args.target, args.ref)
    except subprocess.CalledProcessError as exc:
        message = exc.stderr.decode(errors="replace").strip() if exc.stderr else str(exc)
        print(f"error: {message} (a shallow clone lacks {args.ref})", file=sys.stderr)
        return 2
    for path in written:
        print(f"{path}: {path.stat().st_size} bytes")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
