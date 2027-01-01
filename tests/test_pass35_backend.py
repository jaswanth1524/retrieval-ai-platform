"""Pass 35: backend fixes (Continue's owner, settings merge, sitemap shutdown, mbox, ...)."""

from __future__ import annotations


def test_workspace_settings_update_merges_in_one_step() -> None:
    from api.workspace_settings import WorkspaceSettingsStore

    store = WorkspaceSettingsStore()
    store.put("w", {"answer_language": "fr"})
    merged = {"answer_language": "fr", "rerank_min_score": 0.3}
    assert store.update("w", rerank_min_score=0.3) == merged
    assert store.get("w") == merged
