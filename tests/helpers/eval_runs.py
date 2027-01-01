"""What an eval run is given in place of the real collaborators."""

from __future__ import annotations

from typing import Any

from tests.test_eval_harness import (
    AnsweringRepository,
    FakeEmbeddingProvider,
    FakeReranker,
    _point,
    make_settings,
)


class Collab:
    def __init__(self, generator: Any) -> None:
        self.repository = AnsweringRepository([_point("c1", "a.md"), _point("c2", "b.md")])
        self.embedding_provider = FakeEmbeddingProvider()
        self.reranker = FakeReranker(["c1", "c2"])
        self.generator = generator
        self.settings = make_settings()
