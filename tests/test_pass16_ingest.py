"""Pass 16 ingest fixes: table columns after a blank run, sitemap page names, watched
folders, archives, backups and the rest."""

from __future__ import annotations


def test_verify_reports_what_restore_would_refuse() -> None:
    import io
    import json
    import zipfile

    from api.restore import verify_backup

    documents = [
        {"filename": "ok.txt", "original": "originals/ok.txt", "tags": ["a"]},
        {"filename": "big.txt", "original": "originals/big.txt"},
        {"filename": "moved.txt", "original": "elsewhere/moved.txt"},
        {
            "filename": "tags.txt",
            "original": "originals/tags.txt",
            "tags": ["t"] * 0 + [f"tag{n}" for n in range(30)],
        },
        {"filename": "notes.md", "original": "originals/notes.md", "versions": ["../x"]},
    ]
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        archive.writestr(
            "manifest.json", json.dumps({"manifest_version": 1, "documents": documents})
        )
        archive.writestr("originals/ok.txt", "Intro\nfine")
        archive.writestr("originals/big.txt", "x" * 5000)
        archive.writestr("elsewhere/moved.txt", "Intro\nmoved")
        archive.writestr("originals/tags.txt", "Intro\ntags")
        archive.writestr("originals/notes.md", "Intro\nversioned")

    check = verify_backup(io.BytesIO(buffer.getvalue()), max_original_bytes=1000)

    # Not damage: reported, and the backup is still ok.
    assert not check.problems and check.ok
    assert check.would_restore == 2
    reasons = dict(item.split(": ", 1) for item in check.rejected)
    assert set(reasons) == {"big.txt", "moved.txt", "tags.txt", "notes.md"}
    assert "version id" in reasons["notes.md"]
    assert reasons["big.txt"] == "larger than MAX_UPLOAD_BYTES"
