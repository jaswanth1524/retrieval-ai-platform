"""Pass 32: branches no test reached — the email and mailbox parsers, model-file
colocation fallbacks, and a migration bundle's workspace that can't be unpacked here."""

from __future__ import annotations

import logging
from pathlib import Path

import pytest

from api.documents import DocumentParseError, EmptyDocumentError
from api.parsers.common import collect_parse_warnings
from api.parsers.eml import parse_eml_document
from api.parsers.mbox import parse_mbox_document


def _email(
    body: str,
    *,
    headers: str = "From: ada@example.com\nSubject: Leave\n",
    content_type: str = "text/plain; charset=utf-8",
) -> bytes:
    return (f"{headers}MIME-Version: 1.0\nContent-Type: {content_type}\n\n{body}\n").encode()


def test_an_unknown_charset_is_read_as_utf8_rather_than_failing() -> None:
    sections = parse_eml_document(
        "a.eml", _email("Leave starts Monday.", content_type="text/plain; charset=x-made-up")
    )
    assert "Leave starts Monday." in sections[-1].text


def test_an_html_body_with_no_text_leaves_the_headers() -> None:
    sections = parse_eml_document(
        "a.eml", _email("<html><body>   </body></html>", content_type="text/html")
    )
    assert len(sections) == 1 and "ada@example.com" in sections[0].text


def test_an_email_with_no_headers_and_no_text_is_empty() -> None:
    with pytest.raises(EmptyDocumentError):
        parse_eml_document("a.eml", _email("   ", headers=""))


def test_attachments_are_counted_in_the_log_not_indexed(caplog: pytest.LogCaptureFixture) -> None:
    raw = (
        b"From: ada@example.com\nSubject: Report\nMIME-Version: 1.0\n"
        b'Content-Type: multipart/mixed; boundary="b"\n\n'
        b"--b\nContent-Type: text/plain\n\nSee attached.\n"
        b"--b\nContent-Type: application/pdf\nContent-Disposition: attachment; "
        b'filename="r.pdf"\nContent-Transfer-Encoding: base64\n\nJVBERi0=\n--b--\n'
    )
    with caplog.at_level(logging.INFO, logger="api.parsers.eml"):
        sections = parse_eml_document("a.eml", raw)
    assert "See attached." in sections[-1].text
    assert "1 attachment(s) not indexed" in caplog.text


def test_a_parser_crash_is_a_parse_error(monkeypatch: pytest.MonkeyPatch) -> None:
    import api.parsers.eml as eml

    class Broken:
        def __init__(self, **_: object) -> None:
            pass

        def parsebytes(self, content: bytes) -> object:
            raise ValueError("boom")

    monkeypatch.setattr(eml, "BytesParser", Broken)
    with pytest.raises(DocumentParseError):
        parse_eml_document("a.eml", b"x")


def test_a_mailbox_skips_unreadable_messages_and_says_so() -> None:
    mailbox = (
        b"From ada@example.com Mon Jan  1 00:00:00 2024\n"
        + _email("First message.")
        + b"\nFrom bob@example.com Mon Jan  1 00:00:00 2024\n"
        + _email("   ", headers="")
    )
    with collect_parse_warnings() as warnings:
        sections = parse_mbox_document("box.mbox", mailbox)
    assert {section.page for section in sections} == {1}
    assert warnings == ["1 message(s) had no readable text."]


def test_a_mailbox_with_no_readable_message_is_empty() -> None:
    mailbox = b"From x Mon Jan  1 00:00:00 2024\n" + _email("  ", headers="")
    with pytest.raises(EmptyDocumentError):
        parse_mbox_document("box.mbox", mailbox)


# --- api/model_files.py: the fallbacks when a hard link can't be made -------------------


def test_a_link_to_nothing_is_left_alone(tmp_path: Path) -> None:
    from api.model_files import colocate_model_files

    root = tmp_path
    (root / "dangling").symlink_to(root / "missing.onnx")
    assert colocate_model_files(root) == 0
    assert (root / "dangling").is_symlink()


def test_a_copy_is_made_where_a_hard_link_cant_be(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import api.model_files as model_files

    root = tmp_path
    blob = root / "blobs" / "ab"
    blob.parent.mkdir()
    blob.write_bytes(b"weights")
    snapshot = root / "snapshot"
    snapshot.mkdir()
    (snapshot / "model.onnx_data").symlink_to(blob)

    def no_hard_links(*_: object) -> None:
        raise OSError("cross-device link")

    monkeypatch.setattr(model_files.os, "link", no_hard_links)
    assert model_files.colocate_model_files(snapshot) == 1
    data = snapshot / "model.onnx_data"
    assert not data.is_symlink() and data.read_bytes() == b"weights"


def test_a_read_only_snapshot_is_logged_not_raised(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    import api.model_files as model_files

    root = tmp_path
    (root / "blob").write_bytes(b"w")
    (root / "model.onnx").symlink_to(root / "blob")

    def refuse(*_: object) -> None:
        raise OSError("read-only file system")

    monkeypatch.setattr(model_files.os, "replace", refuse)
    with caplog.at_level(logging.WARNING, logger="api.model_files"):
        assert model_files.colocate_model_files(root) == 0
    assert "Could not move" in caplog.text
    assert not list(root.glob(".*.docrag-link"))
    # A directory that can't be listed replaces nothing.
    assert model_files.colocate_model_files(root / "absent" / "x") == 0


# --- api/routes/migrate.py: a bundle's workspace that can't be unpacked here ------------


@pytest.mark.parametrize(
    ("label", "settings", "existing", "note"),
    [
        ("Not A Name!", {}, [], "not a workspace name"),
        ("hr", {"workspaces_enabled": False}, [], "workspaces are off here"),
        ("hr", {"workspaces_enabled": True}, "full", "workspaces can exist; left out"),
    ],
)
def test_a_workspace_that_cant_exist_here_is_noted_and_skipped(
    monkeypatch: pytest.MonkeyPatch,
    label: str,
    settings: dict[str, object],
    existing: object,
    note: str,
) -> None:
    from types import SimpleNamespace

    import api.routes.migrate as migrate_routes
    from api.imports import BackgroundImport
    from tests.factories import make_test_settings

    names = [f"w{index}" for index in range(migrate_routes.MAX_WORKSPACES)]
    monkeypatch.setattr(
        migrate_routes, "list_workspaces", lambda *_: names if existing == "full" else []
    )
    status = BackgroundImport(
        id="i", kind="migrate", name="b", workspace="", collection="c", started_at=0.0
    )
    server = SimpleNamespace(settings=make_test_settings(**settings), client=None)
    migrate_routes._unpack_workspace(
        None,
        {},
        {"name": label},
        server,
        None,
        None,
        status,  # type: ignore[arg-type]
    )
    assert status.failed == 1
    assert note in status.problems[0]


# --- eval/harness.py: the retrieval baseline gate --------------------------------------


def test_the_retrieval_baseline_gate(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    import copy
    import json

    from eval.harness import _check_baseline

    committed = Path("eval/baselines/handbook_reranked.json")
    baseline = json.loads(committed.read_text())
    assert _check_baseline(copy.deepcopy(baseline), committed, 0.06) == 0

    worse = copy.deepcopy(baseline)
    worse["aggregate"]["chunk"]["hit@1"] -= 0.2
    # The machine only explains a drift (CI's baseline is amd64): noted, still compared.
    worse["fingerprint"]["platform_machine"] = "other"
    assert _check_baseline(worse, committed, 0.06) == 1
    out = capsys.readouterr()
    assert "platform_machine changed since the baseline" in out.out
    assert "chunk: hit@1" in out.err

    # A setting that moves the ranking measures something else: not comparable.
    changed = copy.deepcopy(baseline)
    changed["fingerprint"]["rerank_top_k"] = 99
    assert _check_baseline(changed, committed, 0.06) == 2

    other = copy.deepcopy(baseline)
    other["question_count"] = baseline["question_count"] + 1
    assert _check_baseline(other, committed, 0.06) == 2

    assert _check_baseline(baseline, tmp_path / "missing.json", 0.06) == 2
    listed = tmp_path / "list.json"
    listed.write_text("[]")
    assert _check_baseline(baseline, listed, 0.06) == 2


# --- ANSWER_PARAPHRASES ------------------------------------------------------------------


def test_answer_paraphrases_adds_one_instruction_and_is_in_the_cache_key() -> None:
    from api.answer_cache import answer_cache_key
    from api.generation import answer_messages
    from api.prompting import PARAPHRASE_INSTRUCTION
    from tests.factories import make_test_settings

    off = make_test_settings()
    on = make_test_settings(answer_paraphrases=True)
    assert off.answer_paraphrases is False
    plain = answer_messages("Where's the band-aid box?", [], None, off)
    asked = answer_messages("Where's the band-aid box?", [], None, on)
    assert PARAPHRASE_INSTRUCTION not in plain[-1]["content"]
    assert asked[-1]["content"] == plain[-1]["content"].replace(
        "say so directly.", f"say so directly.\n{PARAPHRASE_INSTRUCTION}"
    )
    assert answer_cache_key("q", on, None) != answer_cache_key("q", off, None)
