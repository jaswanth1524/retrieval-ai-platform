"""Pass 43: what a read-through of pass 42 found (each test fails on the code before)."""

from __future__ import annotations

import io
import logging
import sys
import types
from collections.abc import Sequence
from pathlib import Path
from typing import Any

import httpx
import pytest
import yaml
from pydantic import SecretStr

from api import otel
from api.extraction import ExtractionField, extract_row, parse_extraction
from api.llm import ChatMessage, reset_finish_reason
from api.reranking import RerankedChunk
from api.s3_source import S3Source
from api.settings import AppSettings
from api.watch import FolderWatcher, PathFilter, watched_workspaces
from tests.factories import make_test_settings

ROOT = Path(__file__).resolve().parents[1]


def test_the_ci_scanned_pdf_is_generated_from_a_file_not_an_inline_quoted_script() -> None:
    # The inline `python -c '...'` held "Pillow's" in a comment: the quote ended the
    # shell string, Python ran a truncated script, wrote nothing and exited 0.
    workflow = yaml.safe_load((ROOT / ".github/workflows/ci.yml").read_text())
    steps = workflow["jobs"]["docker-ocr"]["steps"]
    run = next(step["run"] for step in steps if step.get("name", "").startswith("OCR a scanned"))
    assert "make_scanned_pdf.py" in run and "test -s /tmp/scanned.pdf" in run
    assert "docrag:ci-ocr -c" not in run


def test_the_ci_generator_writes_a_pdf() -> None:
    pytest.importorskip("PIL")
    import subprocess

    out = subprocess.run(
        [sys.executable, str(ROOT / ".github/ci/make_scanned_pdf.py")],
        capture_output=True,
        check=True,
    ).stdout
    assert out.startswith(b"%PDF") and len(out) > 1000


