"""The Docker deploy path: uploads received on the data volume, the tmpfs memory check, room
for OCR, the image's layers and its entrypoint."""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

import pytest
import yaml

import api.parsers.ocr_text as ocr_text
import api.storage as storage
from api.doctor import diagnose
from tests.factories import make_test_settings

REPO = Path(__file__).resolve().parent.parent


def _mounts(tmp_path: Path, *lines: str) -> Path:
    path = tmp_path / "mounts"
    path.write_text("\n".join(lines) + "\n")
    return path


def test_a_directory_on_a_tmpfs_is_told_apart_from_one_on_disk(tmp_path: Path) -> None:
    mounts = _mounts(
        tmp_path,
        "overlay / overlay rw 0 0",
        "tmpfs /tmp tmpfs rw,size=2097152k 0 0",
        "/dev/vda1 /app/data ext4 rw 0 0",
    )
    assert storage._is_tmpfs("/tmp", mounts)
    assert storage._is_tmpfs("/tmp/upload", mounts)
    assert not storage._is_tmpfs("/app/data/tmp", mounts)
    # /tmpfoo is not under /tmp.
    assert not storage._is_tmpfs("/tmpfoo", mounts)
    assert not storage._is_tmpfs("/tmp", tmp_path / "missing")


def test_the_memory_room_is_the_limit_less_what_is_used(tmp_path: Path) -> None:
    limit, usage = tmp_path / "memory.max", tmp_path / "memory.current"
    stat = tmp_path / "memory.stat"
    limit.write_text("4294967296\n")
    usage.write_text("3221225472\n")
    cgroup = ((limit, usage, stat, "inactive_file"),)
    assert storage._memory_room(cgroup) == 1024**3
    # Half a GB of it is file cache the kernel would drop: room too.
    stat.write_text("anon 2684354560\ninactive_file 536870912\nactive_file 1\n")
    assert storage._memory_room(cgroup) == 1024**3 + 536870912
    limit.write_text("max\n")
    assert storage._memory_room(cgroup) is None


def test_a_tmpfs_upload_is_bounded_by_the_memory_left(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # A 2 GB tmpfs inside a 4 GB container with 3 GB already used: 1 GB can be received,
    # not 2 (past it the kernel killed the container instead of a 507).
    monkeypatch.setattr(storage, "free_bytes", lambda directory: 2 * 1024**3)
    monkeypatch.setattr(storage, "_is_tmpfs", lambda directory: True)
    monkeypatch.setattr(storage, "_memory_room", lambda: 1024**3)
    assert storage.receiving_room("/tmp") == 1024**3
    # On disk the memory limit has nothing to do with it.
    monkeypatch.setattr(storage, "_is_tmpfs", lambda directory: False)
    assert storage.receiving_room("/app/data/tmp") == 2 * 1024**3


def test_ocr_advice_in_a_container_names_the_image_not_uv(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    real_exists = Path.exists
    monkeypatch.setattr(
        Path, "exists", lambda self: str(self) == "/.dockerenv" or real_exists(self)
    )
    hint = ocr_text.ocr_install_hint()
    assert "UV_EXTRAS=ocr" in hint and "-ocr" in hint and "uv sync" not in hint
    monkeypatch.setattr(Path, "exists", lambda self: False)
    assert "uv sync --extra ocr" in ocr_text.ocr_install_hint()


def test_doctor_warns_when_uv_extras_asks_for_ocr_the_image_lacks() -> None:
    settings = make_test_settings()

    def found(env: dict[str, str], installed: bool) -> list[str]:
        return [
            f.subject
            for f in diagnose(
                settings, environ=env, ocr_installed=lambda: installed, ollama_models=lambda s: []
            )
            if f.level == "warning"
        ]

    assert "UV_EXTRAS" in found({"UV_EXTRAS": "ocr"}, installed=False)
    assert "UV_EXTRAS" not in found({"UV_EXTRAS": "ocr"}, installed=True)
    assert "UV_EXTRAS" not in found({"UV_EXTRAS": ""}, installed=False)


def test_compose_receives_uploads_on_the_data_volume() -> None:
    compose = yaml.safe_load((REPO / "docker-compose.yml").read_text())
    api = compose["services"]["api"]
    env = api["environment"]
    # Not TMPDIR itself: compose would substitute a macOS shell's /var/folders/... path.
    assert env["TMPDIR"] == "${API_TMPDIR:-/app/data/tmp}"
    assert env["IMPORT_SPOOL_DIR"] == "${IMPORT_SPOOL_DIR:-/app/data/imports}"
    assert "docrag_data:/app/data" in api["volumes"]
    pull = api["depends_on"]["ollama-pull"]
    assert pull == {"condition": "service_completed_successfully", "required": False}
    dockerfile = (REPO / "Dockerfile").read_text()
    assert "mkdir -p /app/data/tmp /app/data/imports" in dockerfile
    assert (
        'ENTRYPOINT ["/usr/bin/tini", "-s", "--", "/usr/local/bin/docrag-entrypoint"]' in dockerfile
    )


def _entrypoint(env: dict[str, str]) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["sh", str(REPO / "docker" / "entrypoint.sh"), "sh", "-c", 'echo "ran $TMPDIR"'],
        env={"PATH": os.environ["PATH"], **env},
        capture_output=True,
        text=True,
        check=True,
    )


def test_the_entrypoint_creates_a_hand_set_tmpdir_and_never_clears_it(tmp_path: Path) -> None:
    scratch = tmp_path / "scratch"
    assert _entrypoint({"TMPDIR": str(scratch)}).stdout.strip() == f"ran {scratch}"
    assert scratch.is_dir()
    (scratch / "keep.txt").write_text("x")
    _entrypoint({"TMPDIR": str(scratch)})
    assert (scratch / "keep.txt").exists()
    # Without TMPDIR it only runs the command.
    assert _entrypoint({}).stdout.strip() == "ran"


def test_docrag_init_keeps_background_imports_on_the_data_volume() -> None:
    from cli.admin_commands import init_env

    assert "IMPORT_SPOOL_DIR=./data/imports" in init_env()


ROOT = Path(__file__).resolve().parents[1]


def test_the_ci_scanned_pdf_is_generated_from_a_file_not_an_inline_quoted_script() -> None:
    # The inline `python -c '...'` held "Pillow's" in a comment: the quote ended the
    # shell string, Python ran a truncated script, wrote nothing and exited 0.
    workflow = yaml.safe_load((ROOT / ".github/workflows/ci.yml").read_text())
    steps = workflow["jobs"]["docker-ocr"]["steps"]
    run = next(step["run"] for step in steps if step.get("name", "").startswith("OCR a scanned"))
    assert "make_scanned_pdf.py" in run and "test -s /tmp/scanned.pdf" in run
    assert "docrag:ci-ocr -c" not in run


def test_the_ci_generator_writes_a_pdf() -> None:
    pytest.importorskip("PIL")
    import subprocess

    out = subprocess.run(
        [sys.executable, str(ROOT / ".github/ci/make_scanned_pdf.py")],
        capture_output=True,
        check=True,
    ).stdout
    assert out.startswith(b"%PDF") and len(out) > 1000


def test_compose_gives_the_parse_child_room_for_ocr() -> None:
    from api.parse_isolation import OCR_PARSE_MEMORY_MB

    compose = yaml.safe_load((ROOT / "docker-compose.yml").read_text())
    limit = compose["services"]["api"]["environment"]["PARSE_MEMORY_LIMIT_MB"]
    assert int(limit.split(":-")[1].rstrip("}")) >= OCR_PARSE_MEMORY_MB


def test_every_image_build_refreshes_the_apt_upgrade_layer() -> None:
    # Cached, `apt-get upgrade` stayed as old as the first build that ran it: a fresh
    # build was 24 packages ahead, with fixable HIGH advisories, under the same Dockerfile.
    dockerfile = (ROOT / "Dockerfile").read_text()
    assert dockerfile.index('ARG APT_REFRESH=""') < dockerfile.index("apt-get upgrade")
    for name in ("ci.yml", "release.yml"):
        workflow = yaml.safe_load((ROOT / ".github/workflows" / name).read_text())
        for job in workflow["jobs"].values():
            for step in job.get("steps", []):
                if str(step.get("uses", "")).startswith("docker/build-push-action"):
                    assert "APT_REFRESH=" in str(step["with"].get("build-args", "")), step
                if "docker buildx build" in str(step.get("run", "")):
                    assert "APT_REFRESH=" in step["run"], step
