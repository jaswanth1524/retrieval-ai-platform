"""A keys file with three named API keys."""

from __future__ import annotations

from pathlib import Path

from api.keys import key_table

ALICE, BOB, CAROL = "alice-key-1", "bob-key-2", "carol-key-3"


def keys_file(tmp_path: Path) -> str:
    path = tmp_path / "keys.toml"
    path.write_text(
        key_table("alice", ALICE, "full", ["*"])
        + key_table("bob", BOB, "read", ["legal"])
        + key_table("carol", CAROL, "full", ["default", "hr"])
    )
    return str(path)


def keys_with_a_rate(tmp_path: Path, extra: str = "") -> str:
    path = tmp_path / "keys.toml"
    path.write_text(
        key_table("bob", "bob-key", "full", ["*"])
        + "rate_per_minute = 2\n"
        + key_table("dana", "dana-key", "full", ["*"])
        + extra
    )
    return str(path)
