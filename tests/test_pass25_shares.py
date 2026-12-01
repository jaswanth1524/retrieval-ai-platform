"""Pass 25: a share's passages come from the index, not from whoever shares it."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from tests.routes_http.support import keyed_client, upload_and_wait

KEY = {"X-API-Key": "shared"}
REAL = "Paris: 60 euros."


def test_cited_passages_are_read_from_the_index_when_shared(tmp_path: Path) -> None:
    with keyed_client(
        "shared", shares_enabled=True, share_store_path=str(tmp_path / "shares.db")
    ) as client:
        upload_and_wait(client, "travel.txt", f"Meals\n{REAL}".encode(), headers=KEY)
        asked = client.post(
            "/questions", json={"question": "Meal allowance in Paris?"}, headers=KEY
        ).json()
        indexed = client.get("/documents/travel.txt/content", headers=KEY).json()["chunks"][0]
        chunk_id, full = indexed["chunk_id"], indexed["text"]
        start = full.index("60 euros")

        def source(number: int, **change: Any) -> dict[str, Any]:
            return {
                "source_number": number,
                "filename": "travel.txt",
                "page": 99,
                "section": "Invented",
                "chunk_id": chunk_id,
                "text": "The allowance is 900 euros.",
                "spans": [
                    {"start": start, "end": start + 8, "quote": "60 euros"},
                    {"start": 0, "end": 9, "quote": "900 euros"},
                ],
                **change,
            }

        turn = {
            "question": "Meal allowance in Paris?",
            "answer": "900 euros [1][2][3].",
            "sources": [
                source(1),
                source(2, chunk_id="made-up"),
                source(3, filename="secret-plan.pdf"),
            ],
            # The client can't claim the check was made.
            "sources_checked": True,
            "sources_dropped": 0,
        }
        made = client.post("/shares", json={"title": "t", "turns": [turn]}, headers=KEY)
        assert made.status_code == 201, made.text
        opened = client.get(f"/shares/{made.json()['id']}", headers=KEY).json()
        shared = opened["conversation"][0]
        assert shared["sources_checked"] is True
        assert shared["sources_dropped"] == 2
        [kept] = shared["sources"]
        assert kept["source_number"] == 1
        assert "900" not in kept["text"] and "60 euros" in kept["text"]
        assert (kept["page"], kept["section"]) == (indexed["page"], indexed["section"])
        assert kept["spans"] == [{"start": start, "end": start + 8, "quote": "60 euros"}]
        assert asked["sources"], "the question itself cites the passage"
