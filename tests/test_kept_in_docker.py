"""What a fresh install keeps on disk: originals, word lists and workspace settings, in
Compose and as `docrag init` writes them; an empty value in .env keeps one off."""

from __future__ import annotations

from pathlib import Path

import pytest
import yaml

from api.settings import AppSettings
from cli.admin_commands import init_env

_KEPT = {
    "RAW_DOCUMENT_DIR": "./data/originals",
    "WORKSPACE_SETTINGS_PATH": "./data/workspace-settings.db",
    "GLOSSARY_PATH": "./data/glossary.db",
}


@pytest.mark.parametrize(("name", "path"), _KEPT.items())
def test_compose_keeps_it_unless_env_empties_it(name: str, path: str) -> None:
    compose = yaml.safe_load(
        (Path(__file__).resolve().parent.parent / "docker-compose.yml").read_text()
    )
    # "-", not ":-": an empty value in .env is somebody's choice to keep nothing.
    assert compose["services"]["api"]["environment"][name] == f"${{{name}-{path}}}"


@pytest.mark.parametrize(("name", "path"), _KEPT.items())
def test_init_writes_it(name: str, path: str) -> None:
    assert f"{name}={path}" in init_env().splitlines()


def test_the_settings_themselves_keep_nothing() -> None:
    """Run without Docker, the server writes nothing it wasn't asked to."""

    fields = AppSettings.model_fields
    assert not any(fields[name.lower()].default for name in _KEPT)
