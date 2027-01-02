"""CLI profiles: where the address and the key come from, and where a key may go."""

from __future__ import annotations

import io
import subprocess
from pathlib import Path
from typing import Any

import pytest

from cli import __main__ as cli_main
from cli.client import DocragClient
from cli.config import Profile, ProfileError, load_profile, resolve


def run(client: DocragClient | None, *argv: str) -> tuple[int, str]:
    out = io.StringIO()
    return cli_main.main(list(argv), client=client, out=out), out.getvalue()


def write_config(tmp_path: Path, text: str, monkeypatch: pytest.MonkeyPatch) -> Path:
    path = tmp_path / "config.toml"
    path.write_text(text)
    monkeypatch.setenv("DOCRAG_CONFIG", str(path))
    for name in ("DOCRAG_URL", "DOCRAG_API_KEY", "DOCRAG_WORKSPACE", "DOCRAG_PROFILE"):
        monkeypatch.delenv(name, raising=False)
    return path


def test_a_profile_is_read_with_its_key_from_the_named_variable(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    write_config(
        tmp_path,
        '[default]\nurl = "http://one"\n\n[profiles.prod]\nurl = "https://two"\n'
        'workspace = "legal"\nkey_env = "PROD_KEY"\n',
        monkeypatch,
    )
    monkeypatch.setenv("PROD_KEY", "s3cret")

    assert load_profile(None) == Profile(url="http://one")
    prod = load_profile("prod")
    assert prod == Profile(url="https://two", workspace="legal", key_env="PROD_KEY")
    assert prod is not None and prod.api_key() == "s3cret"
    monkeypatch.setenv("DOCRAG_PROFILE", "prod")
    assert load_profile(None) == prod


def test_flags_win_over_the_environment_which_wins_over_the_profile(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv("DOCRAG_URL", raising=False)
    assert resolve("http://flag", "DOCRAG_URL", "http://profile") == "http://flag"
    assert resolve(None, "DOCRAG_URL", "http://profile") == "http://profile"
    monkeypatch.setenv("DOCRAG_URL", "http://env")
    # None: the client reads the environment itself.
    assert resolve(None, "DOCRAG_URL", "http://profile") is None


@pytest.mark.parametrize(
    ("text", "message"),
    [
        ('[default]\napi_key = "x"\n', "holds a key"),
        ("[default]\nurl = 3\n", "must be a string"),
        ('[default]\nproxy = "x"\n', "unknown settings"),
        ("[default\n", "config.toml"),
    ],
)
def test_a_bad_config_file_is_named(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, text: str, message: str
) -> None:
    write_config(tmp_path, text, monkeypatch)
    with pytest.raises(ProfileError, match=message):
        load_profile(None)


def test_an_unknown_profile_stops_the_command(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    write_config(tmp_path, '[profiles.a]\nurl = "http://a"\n', monkeypatch)
    code, _ = run(None, "--profile", "b", "status")
    assert code == 2
    assert "no profile 'b' (it has: a)" in capsys.readouterr().err


def test_completion_scripts_need_no_server_and_parse(tmp_path: Path) -> None:
    code, script = run(None, "completion", "bash")
    assert code == 0
    assert "complete -F _docrag docrag" in script
    assert "--answer-format) COMPREPLY" in script
    path = tmp_path / "docrag.bash"
    path.write_text(script)
    probe = (
        f'source {path}; COMP_WORDS=(docrag work); COMP_CWORD=1; _docrag; echo "${{COMPREPLY[*]}}"'
    )
    shown = subprocess.run(["bash", "-c", probe], capture_output=True, text=True, check=True)
    assert shown.stdout.split() == ["workspaces"]
    assert run(None, "completion", "zsh")[1].startswith("(( $+functions[compdef] ))")


def test_cli_warns_when_a_key_would_cross_the_network_unencrypted(
    capsys: pytest.CaptureFixture[str],
) -> None:
    from cli import client

    client._warned_plain_http.clear()
    client._warn_if_plain_http("http://localhost:8000")
    client._warn_if_plain_http("http://127.0.0.1:8000")
    client._warn_if_plain_http("https://docs.example.com")
    assert capsys.readouterr().err == ""
    client._warn_if_plain_http("http://docs.example.com")
    client._warn_if_plain_http("http://docs.example.com/other")
    said = capsys.readouterr().err
    assert said.count("unencrypted") == 1 and "docs.example.com" in said


def test_a_named_profile_never_gets_the_environment_key(
    tmp_path: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    import cli.__main__ as cli_main

    config = tmp_path / "config.toml"
    config.write_text(
        '[profiles.staging]\nurl = "http://staging:8000"\nkey_env = "STAGING_KEY"\n'
        '[profiles.bare]\nurl = "http://bare:8000"\n'
    )
    monkeypatch.setenv("DOCRAG_CONFIG", str(config))
    monkeypatch.setenv("DOCRAG_API_KEY", "production-key")
    monkeypatch.setenv("STAGING_KEY", "staging-key")
    monkeypatch.delenv("DOCRAG_URL", raising=False)
    made: list[tuple[Any, Any]] = []

    class _Client:
        def __init__(self, url: Any, key: Any, **_: Any) -> None:
            made.append((url, key))

        def close(self) -> None:
            pass

    monkeypatch.setattr(cli_main, "DocragClient", _Client)
    monkeypatch.setitem(cli_main.COMMANDS, "access", lambda *_: 0)
    assert cli_main.main(["--profile", "staging", "access"]) == 0
    assert cli_main.main(["--profile", "bare", "access"]) == 0
    key_file = tmp_path / "key"
    key_file.write_text("from-file\n")
    assert cli_main.main(["--profile", "bare", "--api-key-file", str(key_file), "access"]) == 0
    assert made == [
        ("http://staging:8000", "staging-key"),
        ("http://bare:8000", ""),
        ("http://bare:8000", "from-file"),
    ]


def test_a_profiles_key_never_goes_to_another_server(
    tmp_path: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    import cli.__main__ as cli_main

    config = tmp_path / "config.toml"
    config.write_text('[profiles.prod]\nurl = "http://prod:8000"\nkey_env = "PROD_KEY"\n')
    monkeypatch.setenv("DOCRAG_CONFIG", str(config))
    monkeypatch.setenv("PROD_KEY", "prod-key")
    monkeypatch.delenv("DOCRAG_API_KEY", raising=False)
    monkeypatch.delenv("DOCRAG_URL", raising=False)
    made: list[tuple[Any, Any]] = []

    class _Made:
        def __init__(self, url: Any, key: Any, **_: Any) -> None:
            made.append((url, key))

        def close(self) -> None:
            pass

    monkeypatch.setattr(cli_main, "DocragClient", _Made)
    monkeypatch.setitem(cli_main.COMMANDS, "access", lambda *_: 0)
    assert cli_main.main(["--profile", "prod", "--url", "http://other:8000", "access"]) == 0
    assert cli_main.main(["--profile", "prod", "--url", "HTTP://PROD:8000/", "access"]) == 0
    monkeypatch.setenv("DOCRAG_URL", "http://elsewhere:8000")
    assert cli_main.main(["--profile", "prod", "access"]) == 0
    assert made == [
        ("http://other:8000", ""),
        ("HTTP://PROD:8000/", "prod-key"),
        (None, ""),
    ]


def test_a_key_from_stdin_leaves_the_rest_of_stdin(monkeypatch: pytest.MonkeyPatch) -> None:
    import argparse

    from cli.__main__ import _flag_key

    stdin = io.StringIO("the-key\nWhat is covered?\n")
    monkeypatch.setattr("sys.stdin", stdin)
    assert _flag_key(argparse.Namespace(api_key_file="-", api_key=None)) == "the-key"
    assert stdin.read() == "What is covered?\n"


def test_a_dns_name_starting_with_127_is_not_loopback(
    capsys: pytest.CaptureFixture[str],
) -> None:
    from cli import client as cli_client

    cli_client._warned_plain_http.clear()
    cli_client._warn_if_plain_http("http://127.0.0.1:8000")
    cli_client._warn_if_plain_http("http://[::1]:8000")
    assert capsys.readouterr().err == ""
    cli_client._warn_if_plain_http("http://127.docs.example.com")
    assert "unencrypted" in capsys.readouterr().err
