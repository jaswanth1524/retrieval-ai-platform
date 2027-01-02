"""QDRANT_VECTORS_ON_DISK: sent only when asked, applied in place."""

from __future__ import annotations

from typing import Any

from qdrant_client import models

from tests.factories import make_test_settings


def test_vectors_on_disk_is_sent_only_when_asked() -> None:
    from api.qdrant_schema import dense_vectors_config

    plain = make_test_settings()
    assert dense_vectors_config(plain)[plain.qdrant_dense_vector_name].on_disk is None
    on_disk = make_test_settings(qdrant_vectors_on_disk=True)
    assert dense_vectors_config(on_disk)[on_disk.qdrant_dense_vector_name].on_disk is True


def test_vectors_on_disk_is_applied_in_place_only_when_it_differs() -> None:
    from unittest.mock import MagicMock

    from api.qdrant_schema import ensure_vectors_on_disk

    def info(on_disk: bool | None, settings: Any) -> MagicMock:
        collection = MagicMock()
        collection.config.params.vectors = {
            settings.qdrant_dense_vector_name: models.VectorParams(
                size=3, distance=models.Distance.COSINE, on_disk=on_disk
            )
        }
        return collection

    wanted = make_test_settings(qdrant_vectors_on_disk=True)
    plain = make_test_settings()
    client = MagicMock()
    ensure_vectors_on_disk(client, wanted, info(True, wanted))
    ensure_vectors_on_disk(client, plain, info(None, plain))
    ensure_vectors_on_disk(client, plain, info(False, plain))
    client.update_collection.assert_not_called()

    ensure_vectors_on_disk(client, wanted, info(None, wanted))
    sent = client.update_collection.call_args.kwargs["vectors_config"]
    assert sent[wanted.qdrant_dense_vector_name].on_disk is True

    ensure_vectors_on_disk(client, plain, info(True, plain))
    sent = client.update_collection.call_args.kwargs["vectors_config"]
    assert sent[plain.qdrant_dense_vector_name].on_disk is False
