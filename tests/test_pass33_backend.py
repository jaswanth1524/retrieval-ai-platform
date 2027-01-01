"""Pass 33: backend efficiency and gap fixes."""

from __future__ import annotations

from typing import Any


def test_a_rate_limit_counts_each_question_of_a_batch() -> None:
    # One token per request let a 20-question batch cost what one question does.
    from tests.routes_http.support import keyed_client

    with keyed_client("", rate_limit_per_minute=4) as client:
        # Three questions: three of the four tokens.
        assert (
            client.post("/questions/batch", json={"questions": ["a?", "b?", "c?"]}).status_code
            == 200
        )
        refused = client.post("/questions/batch", json={"questions": ["d?", "e?"]})
        assert refused.status_code == 429
        assert int(refused.headers["retry-after"]) >= 1
        assert "each of its questions" in refused.json()["detail"]


def test_a_batch_bigger_than_the_rate_limit_still_goes_on_a_full_bucket() -> None:
    # Its own token taken by the guard, a batch past the limit could never be charged.
    from tests.routes_http.support import keyed_client

    with keyed_client("", rate_limit_per_minute=4) as client:
        batch = {"questions": [f"q{n}?" for n in range(10)]}
        assert client.post("/questions/batch", json=batch).status_code == 200
        refused = client.post("/questions/batch", json={"questions": ["a?", "b?"]})
        assert refused.status_code == 429


def test_a_cost_past_the_bucket_takes_the_whole_bucket() -> None:
    from api.rate_limit import RateLimiter

    now = [0.0]
    limiter = RateLimiter(4, clock=lambda: now[0])
    assert limiter.take("c", cost=10) == 0.0  # a full bucket: allowed, emptied
    assert limiter.take("c") > 0
    now[0] += 60.0
    assert limiter.take("c", cost=3) == 0.0
    assert limiter.take("c", cost=2) > 0


def test_mcp_add_file_sends_no_hidden_file_without_a_root(monkeypatch: Any, tmp_path: Any) -> None:
    import pytest
    from mcp.server.mcpserver.exceptions import ToolError

    from cli.mcp_server import _readable_file

    secret = tmp_path / ".docker" / "config.json"
    secret.parent.mkdir()
    secret.write_text("{}")
    dotenv = tmp_path / ".env"
    dotenv.write_text("KEY=1")
    plain = tmp_path / "notes.md"
    plain.write_text("# Notes")
    # Pass 37: without a root nothing is sent at all.
    monkeypatch.delenv("DOCRAG_MCP_FILE_ROOT", raising=False)
    with pytest.raises(ToolError, match="DOCRAG_MCP_FILE_ROOT"):
        _readable_file(str(plain))
    # Under a root (pass 36): a root of $HOME still holds ~/.docker and .env files.
    monkeypatch.setenv("DOCRAG_MCP_FILE_ROOT", str(tmp_path))
    for hidden in (secret, dotenv, tmp_path / ".docker" / ".." / ".env"):
        with pytest.raises(ToolError, match="hidden"):
            _readable_file(str(hidden))
    assert _readable_file(str(plain)) == plain.resolve()
    # A ".." on the way is not a hidden folder.
    assert _readable_file(str(tmp_path / "sub" / ".." / "notes.md")) == plain.resolve()
