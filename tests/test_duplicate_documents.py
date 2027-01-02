"""Identical documents, listed and deleted (``docrag dedupe``)."""

from __future__ import annotations

from typing import Any

from api.dependencies import clear_dependency_caches
from tests.helpers.answers import LEAVE_DOC, answering_client
from tests.routes_http.support import upload_and_wait


def test_docrag_dedupe_lists_and_deletes_copies() -> None:
    import io
    import json

    from cli.__main__ import main
    from cli.client import DocragClient

    with answering_client("unused") as client:
        for name in ("a.txt", "b.txt", "c.txt"):
            assert upload_and_wait(client, name, LEAVE_DOC)["state"] == "done"
        cli = DocragClient("http://testserver", None, http=client)
        out = io.StringIO()
        assert main(["dedupe"], client=cli, out=out) == 1
        assert "keep a.txt; copies: b.txt, c.txt" in out.getvalue()
        out = io.StringIO()
        assert main(["dedupe", "--delete", "--json"], client=cli, out=out) == 0
        assert json.loads(out.getvalue())["deleted"] == ["b.txt", "c.txt"]
        assert client.get("/documents").json()["filenames"] == ["a.txt"]
    clear_dependency_caches()


def test_the_duplicate_report_lists_identical_documents() -> None:
    with answering_client("unused") as client:
        for name in ("a.txt", "b.txt"):
            assert upload_and_wait(client, name, LEAVE_DOC)["state"] == "done"
        assert upload_and_wait(client, "c.txt", b"Other\nsomething else")["state"] == "done"
        report = client.get("/documents/duplicates").json()
        assert report["copies"] == 1
        (group,) = report["groups"]
        assert group["filenames"] == ["a.txt", "b.txt"] and group["chunk_count"] >= 1
    clear_dependency_caches()


def test_duplicate_groups_leave_out_incomplete_copies_and_put_the_best_one_first() -> None:
    from api.repository import DocumentMetadata
    from api.routes.documents_read import duplicate_groups

    def meta(**values: Any) -> DocumentMetadata:
        return DocumentMetadata(
            chunk_count=values.pop("chunk_count", 3),
            page_count=1,
            byte_size=10,
            uploaded_at=None,
            content_sha256="same",
            document_chunks=3,
            **values,
        )

    metadata = {
        "a.txt": meta(),
        "b.txt": meta(tags=("hr",)),
        "c.txt": meta(source_url="https://example.com/c"),
        # A write cut off part way: same hash, fewer points than it meant to write.
        "0-partial.txt": meta(chunk_count=1, tags=("hr", "x"), incomplete=True),
    }
    assert duplicate_groups(metadata) == [["b.txt", "c.txt", "a.txt"]]


def test_dedupe_goes_on_past_a_copy_it_cant_delete() -> None:
    import argparse
    import io
    import json

    from cli.client import DocragError
    from cli.document_commands import cmd_dedupe

    class _Client:
        deleted: list[str] = []

        def duplicates(self) -> dict[str, Any]:
            return {"groups": [{"filenames": ["a", "b", "c"]}]}

        def delete(self, name: str) -> None:
            if name == "b":
                raise DocragError("409: busy")
            self.deleted.append(name)

    out = io.StringIO()
    code = cmd_dedupe(_Client(), argparse.Namespace(delete=True, json=True), out)  # type: ignore[arg-type]
    report = json.loads(out.getvalue())
    assert code == 1 and report["deleted"] == ["c"] and list(report["failed"]) == ["b"]


def test_dedupe_merge_gives_the_kept_copy_every_tag_first() -> None:
    import argparse
    import io

    from cli.document_commands import cmd_dedupe

    calls: list[Any] = []

    class _Client:
        def duplicates(self) -> dict[str, Any]:
            return {"groups": [{"filenames": ["a", "b"]}]}

        def documents(self) -> dict[str, Any]:
            return {"tags": {"a": ["hr"], "b": ["legal", "hr"]}}

        def set_tags(self, name: str, tags: list[str]) -> list[str]:
            calls.append(("tags", name, tags))
            return tags

        def delete(self, name: str) -> None:
            calls.append(("delete", name))

    out = io.StringIO()
    args = argparse.Namespace(delete=True, merge=True, json=False)
    assert cmd_dedupe(_Client(), args, out) == 0  # type: ignore[arg-type]
    assert calls == [("tags", "a", ["hr", "legal"]), ("delete", "b")]
