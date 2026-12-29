"""The tests' in-process Qdrant takes one call at a time (tests/local_qdrant_lock.py)."""

from __future__ import annotations

import threading

import pytest
from qdrant_client import QdrantClient, models
from qdrant_client.local.local_collection import LocalCollection


def test_a_read_waits_for_a_collections_first_points(monkeypatch: pytest.MonkeyPatch) -> None:
    client = QdrantClient(":memory:")
    client.create_collection(
        "docs", vectors_config=models.VectorParams(size=3, distance=models.Distance.COSINE)
    )
    wanted = models.Filter(must=[models.FieldCondition(key="n", match=models.MatchValue(value=1))])
    half_written, read = threading.Event(), threading.Event()
    outcome: list[object] = []
    add_point = LocalCollection._add_point

    def paused(self: LocalCollection, point: models.PointStruct) -> None:
        # Where another thread could cut in: the payload is there, the vectors aren't.
        self.payload.append({"n": 1})
        half_written.set()
        read.wait(0.3)
        self.payload.pop()
        add_point(self, point)

    def reader() -> None:
        assert half_written.wait(10)
        try:
            outcome.append(len(client.scroll("docs", scroll_filter=wanted)[0]))
        except Exception as exc:
            outcome.append(exc)
        read.set()

    monkeypatch.setattr(LocalCollection, "_add_point", paused)
    thread = threading.Thread(target=reader)
    thread.start()
    client.upsert("docs", [models.PointStruct(id=1, vector=[1.0, 0.0, 0.0], payload={"n": 1})])
    thread.join(timeout=10)

    assert outcome == [1]
