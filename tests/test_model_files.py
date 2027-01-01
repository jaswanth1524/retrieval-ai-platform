"""Model files are kept beside their model, where ONNX Runtime looks for external data."""

from __future__ import annotations

import logging
import os
from pathlib import Path
from types import SimpleNamespace

import pytest

from api.model_files import colocate, colocate_model_files, model_directory


def _snapshot(tmp_path: Path) -> Path:
    """The huggingface_hub 1.x layout: a snapshot of links into a sharded blob store."""

    for shard, blob, body in (("29", "graph", b"graph"), ("9e", "weights", b"weights")):
        (tmp_path / "blobs" / shard).mkdir(parents=True)
        (tmp_path / "blobs" / shard / blob).write_bytes(body)
    snapshot = tmp_path / "models--x" / "snapshots" / "rev"
    snapshot.mkdir(parents=True)
    (snapshot / "model.onnx").symlink_to(tmp_path / "blobs" / "29" / "graph")
    (snapshot / "model.onnx_data").symlink_to(tmp_path / "blobs" / "9e" / "weights")
    (snapshot / "config.json").write_text("{}")
    (tmp_path / "blobs" / "aa").mkdir()
    (tmp_path / "blobs" / "aa" / "quantized").write_bytes(b"quantized")
    (snapshot / "onnx").mkdir()
    (snapshot / "onnx" / "model_quantized.onnx").symlink_to(tmp_path / "blobs" / "aa" / "quantized")
    return snapshot


def test_links_become_hard_links_to_the_same_blobs(tmp_path: Path) -> None:
    snapshot = _snapshot(tmp_path)

    assert colocate_model_files(snapshot) == 3
    graph, weights = snapshot / "model.onnx", snapshot / "model.onnx_data"
    assert not graph.is_symlink() and not weights.is_symlink()
    # What ONNX Runtime compares: both now resolve into the snapshot itself.
    assert graph.resolve().parent == weights.resolve().parent == snapshot.resolve()
    # The same files, not copies.
    assert os.path.samefile(weights, tmp_path / "blobs" / "9e" / "weights")
    assert weights.read_bytes() == b"weights"
    assert (snapshot / "config.json").read_text() == "{}"
    assert sorted(p.name for p in snapshot.iterdir()) == [
        "config.json",
        "model.onnx",
        "model.onnx_data",
        "onnx",
    ]
    nested = snapshot / "onnx" / "model_quantized.onnx"
    assert not nested.is_symlink() and nested.read_bytes() == b"quantized"
    assert colocate_model_files(snapshot) == 0  # nothing left to do


def test_a_fastembed_model_is_found_through_its_wrapper(tmp_path: Path) -> None:
    snapshot = _snapshot(tmp_path)
    wrapper = SimpleNamespace(model=SimpleNamespace(_model_dir=str(snapshot)))

    assert model_directory(wrapper) == snapshot
    colocate(wrapper)
    assert not (snapshot / "model.onnx_data").is_symlink()

    # A test double (no download directory) is left alone.
    assert model_directory(object()) is None
    colocate(object())
    assert colocate_model_files(tmp_path / "missing") == 0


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
