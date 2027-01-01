"""Pass 47: notifications, the watcher, the command line and the eval harness (each test
fails on the code before)."""

from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from eval.harness import RetrievalExample, partial_path, run_answer_eval
from eval.harness import main as harness_main
from tests.factories import make_test_settings

# ---- E2-E6: what the server says and keeps -------------------------------------------------


# ---- E7-E9: the command line ---------------------------------------------------------------


def test_a_dataset_that_is_not_there_is_an_error_line(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    assert harness_main(["validate", str(tmp_path / "missing.jsonl")]) == 2
    assert "missing.jsonl" in capsys.readouterr().err


# ---- E10: docrag-mcp's options -------------------------------------------------------------


# ---- E11: the eval harness -----------------------------------------------------------------


def _collaborators(model: str) -> Any:
    class Broken:
        def __getattr__(self, name: str) -> Any:
            raise RuntimeError("not reached")

    return SimpleNamespace(
        settings=make_test_settings(llm_model=model),
        repository=Broken(),
        embedding_provider=Broken(),
        reranker=Broken(),
        generator=Broken(),
    )


def test_a_resumed_run_refuses_another_models_answers(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    output = tmp_path / "answers.json"
    examples = [RetrievalExample("q", None, frozenset({"a.md"}), frozenset())]
    run_answer_eval(examples, _collaborators("llama3.1:8b"), output)
    first = json.loads(output.read_text())["examples"][0]
    kept = json.dumps({"index": 0, "row": {**first, "error": None, "answer": "from llama"}})
    fingerprint = {"fingerprint": {"llm_model": "ollama_chat/llama3.1:8b"}}
    partial_path(output).write_text(json.dumps(fingerprint) + "\n" + kept + "\n")

    assert run_answer_eval(examples, _collaborators("qwen2.5"), output, resume=True) == 2
    assert "llm_model: ollama_chat/llama3.1:8b (now ollama_chat/qwen2.5)" in capsys.readouterr().err

    run_answer_eval(examples, _collaborators("llama3.1:8b"), output, resume=True)
    assert "resuming: 1 of 1" in capsys.readouterr().out


def test_an_arm_is_refused_for_a_server(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    dataset = tmp_path / "set.jsonl"
    dataset.write_text('{"question": "q", "relevant_filenames": ["a.md"]}\n')
    argv = ["retrieval", str(dataset), "--server", "http://127.0.0.1:9", "--arm", "dense"]

    assert harness_main(argv) == 2
    assert "--arm" in capsys.readouterr().err
