"""Calibrating the relevance bar from the traces."""

from __future__ import annotations

from typing import Any

from api.dependencies import clear_dependency_caches
from tests.helpers.answers import answering_client


def test_calibrate_reports_and_applies_the_workspaces_suggested_bar(monkeypatch: Any) -> None:
    import api.routes.traces as trace_routes
    from api.relevance import ScoreReport

    def report(*args: Any, **kwargs: Any) -> ScoreReport:
        return ScoreReport(
            current_min_score=0.2,
            bin_edges=[0.0, 1.0],
            answered=[25],
            unanswered=[25],
            answered_count=25,
            unanswered_count=25,
            suggested_min_score=0.35,
            note="from 50 traced questions",
            would_change=4,
        )

    monkeypatch.setattr(trace_routes, "score_report", report)
    with answering_client("unused") as client:
        dry = client.post("/admin/calibrate", json={})
        assert dry.status_code == 200 and dry.json()["applied"] is False
        assert dry.json()["suggested_min_score"] == 0.35
        applied = client.post("/admin/calibrate", json={"apply": True}).json()
        assert applied["applied"] is True
        kept = client.get("/workspaces/default/settings").json()
        assert kept["settings"]["rerank_min_score"] == 0.35, kept

        monkeypatch.setattr(
            trace_routes,
            "score_report",
            lambda *a, **k: report().__class__(
                **{**report().__dict__, "suggested_min_score": None}
            ),
        )
        assert client.post("/admin/calibrate", json={"apply": True}).status_code == 409
    clear_dependency_caches()


def test_docrag_traces_report_apply_calibrates_the_workspace(monkeypatch: Any) -> None:
    import io

    import api.routes.traces as trace_routes
    from api.relevance import ScoreReport
    from cli.__main__ import main
    from cli.client import DocragClient

    monkeypatch.setattr(
        trace_routes,
        "score_report",
        lambda *a, **k: ScoreReport(0.2, [0.0, 1.0], [25], [25], 25, 25, 0.4, "ok", 3),
    )
    with answering_client("unused") as client:
        out = io.StringIO()
        code = main(
            ["traces", "report", "--apply"],
            client=DocragClient("http://testserver", None, http=client),
            out=out,
        )
        assert code == 0, out.getvalue()
        assert "applied: this workspace now uses RERANK_MIN_SCORE=0.4" in out.getvalue()
    clear_dependency_caches()
