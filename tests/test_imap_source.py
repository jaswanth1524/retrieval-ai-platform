"""A mailbox watched like a folder (IMAP_HOST, api/imap_source.py)."""

from __future__ import annotations

import datetime as dt
import logging
import ssl

import pytest
from pydantic import ValidationError

from api.doctor import diagnose
from api.imap_source import (
    ImapSource,
    MailboxError,
    arrival_time,
    check_mailbox,
    folder_argument,
    message_name,
    search_date,
)
from api.watch import (
    FolderScan,
    FolderWatcher,
    PathFilter,
    check_source_workspaces,
    watched_workspaces,
)
from tests.factories import make_test_settings
from tests.helpers.imap import PASSWORD, USER, Mail, Mailbox, mail, mailbox

LIMIT = 10**6


def _scan(source: ImapSource, limit: int = LIMIT) -> FolderScan:
    return source.scan(limit, PathFilter(), keep_paths=False)


def _one(source: ImapSource) -> str:
    (name,) = _scan(source).files
    return name


class _Index:
    """The documents a watcher made, and the watcher."""

    def __init__(self, box: Mailbox, **settings: object) -> None:
        self.documents: dict[str, float | None] = {}
        self.sent: list[str] = []
        self.contents: dict[str, bytes] = {}
        self.restart(box, **settings)

    def restart(self, box: Mailbox, **settings: object) -> None:
        config = box.settings(**settings)
        self.source = ImapSource(config)
        self.watcher = FolderWatcher(
            config.model_copy(update={"watch_delete_missing": config.imap_delete_missing}),
            lambda: dict(self.documents),
            self._enqueue,
            lambda name: self.documents.pop(name) and None,
            source=self.source,
            list_owned=lambda: set(self.documents),
        )

    def _enqueue(self, name: str, content: bytes, mtime: float) -> str:
        self.sent.append(name)
        self.contents[name] = content
        self.documents[name] = mtime
        return f"job-{len(self.sent)}"

    def passes(self, count: int = 2) -> None:
        for _ in range(count):
            self.watcher.scan_once()


def test_messages_are_indexed_whole_and_nothing_in_the_mailbox_changes() -> None:
    first = mail("Invoice 42", message_id="a@x")
    with mailbox(messages={3: first, 9: mail("Lease", message_id="b@x")}) as box:
        index = _Index(box)
        index.passes(3)
        assert len(index.sent) == 2
        invoice = next(name for name in index.sent if name.startswith("Invoice 42 "))
        assert invoice.endswith(".eml") and index.contents[invoice] == first.content
        assert index.documents[invoice] == arrival_time(first.arrived)
        said = " ".join(box.commands).upper()
    assert "EXAMINE" in said and "SELECT" not in said and "STORE" not in said
    assert "BODY[" not in said  # only BODY.PEEK[: a plain BODY[ marks a message as read


def test_one_connection_a_pass_signed_out_after_it() -> None:
    with mailbox(messages={n: mail(f"M{n}", message_id=f"{n}@x") for n in range(1, 6)}) as box:
        _Index(box).passes(2)
        assert box.connections == 2
        assert box.commands.count("LOGOUT") == 2


def test_headers_are_asked_for_once() -> None:
    with mailbox(messages={1: mail("One", message_id="1@x")}) as box:
        source = ImapSource(box.settings())
        for _ in range(3):
            _scan(source)
            source.finished()
        box.messages[2] = mail("Two", message_id="2@x")
        assert len(_scan(source).files) == 2
        asked = [c.split()[2] for c in box.commands if c.startswith("UID FETCH")]
    assert asked == ["1", "2"]


def test_a_renumbered_folder_is_the_same_documents() -> None:
    with mailbox(messages={1: mail("One", message_id="1@x")}) as box:
        index = _Index(box)
        index.passes()
        box.validity, box.messages = 8, {5: box.messages[1]}
        index.passes(3)
        assert len(index.sent) == 1


def test_two_copies_of_a_message_are_one_document_that_stays_put() -> None:
    copy = mail("One", message_id="1@x", arrived="18-Jul-2026 09:00:00 +0000")
    with mailbox(messages={1: mail("One", message_id="1@x"), 2: copy}) as box:
        index = _Index(box)
        index.passes(4)
        assert len(index.sent) == 1


@pytest.mark.parametrize(
    "subject",
    [
        "../../etc/passwd",
        "a/b\\c: d?",
        ".hidden",
        "x" * 400,
        "ü" * 300,
        "=?utf-8?B?UmVjaG51bmcgw7xiZXIgMTAwIOKCrA==?=",
        "=?utf-8?B?broken",
        "",
        "...",
        "CON",
    ],
)
def test_any_subject_makes_a_valid_name(subject: str) -> None:
    name = message_name(f"Message-ID: <1@x>\r\nSubject: {subject}\r\n\r\n".encode(), 10, 0.0)
    assert name.endswith(".eml") and "/" not in name and "\\" not in name
    assert len(name.encode()) <= 255 and not name.startswith(".")
    assert name == message_name(
        f"Subject: {subject}\r\nMESSAGE-ID:   <1@x>\r\n\r\n".encode(), 99, 5.0
    )


def test_a_subject_is_read_as_a_mail_program_shows_it() -> None:
    encoded = b"Subject: =?utf-8?B?UmVjaG51bmcgw7xiZXIgMTAw?=\r\nMessage-ID: <1@x>\r\n\r\n"
    assert message_name(encoded, 1, 0.0).startswith("Rechnung über 100 ")


def test_messages_without_an_id_are_told_apart() -> None:
    header = b"Subject: Scan\r\n\r\n"
    assert message_name(header, 10, 1.0) != message_name(header, 11, 1.0)
    assert message_name(header, 10, 1.0) != message_name(header, 10, 2.0)


def test_mail_past_the_window_keeps_its_document_and_deleted_mail_does_not() -> None:
    today = dt.datetime.now(dt.UTC)
    old = today - dt.timedelta(days=40)

    def when(moment: dt.datetime) -> str:
        return f"{search_date(moment.date())} {moment:%H:%M:%S} +0000"

    with mailbox(
        messages={
            1: mail("Old", message_id="1@x", arrived=when(old)),
            2: mail("New", message_id="2@x", arrived=when(today)),
            3: mail("Gone", message_id="3@x", arrived=when(today)),
        }
    ) as box:
        index = _Index(box, imap_delete_missing=True, imap_since_days=60)
        index.passes()
        assert len(index.documents) == 3
        # The window moves past the old one, over a restart too.
        index.restart(box, imap_delete_missing=True, imap_since_days=30)
        box.messages[3].deleted = True
        index.passes(3)
        assert sorted(name.split()[0] for name in index.documents) == ["New", "Old"]


def test_a_listing_that_fails_deletes_nothing() -> None:
    with mailbox(messages={1: mail("One", message_id="1@x")}) as box:
        index = _Index(box, imap_delete_missing=True)
        index.passes()
        box.password = "changed"
        index.passes(2)
        assert len(index.documents) == 1
        (problem,) = index.watcher.status().problems
        assert "sign-in" in problem


def test_a_connection_lost_in_a_pass_is_made_again_once() -> None:
    messages = {n: mail(f"M{n}", message_id=f"{n}@x") for n in range(1, 4)}
    with mailbox(messages=messages, drops=1) as box:
        index = _Index(box)
        index.passes(2)
        assert len(index.sent) == 3
    with mailbox(messages=messages, drops=99) as box:
        index = _Index(box)
        index.passes(2)
        assert index.sent == []
        # One listing's connection, the next pass's, and one more: not one per message.
        assert box.connections == 3


def test_odd_replies_are_read_by_their_own_number() -> None:
    messages = {n: mail(f"M{n}", f"Body {n}", message_id=f"{n}@x") for n in (1, 2, 3)}
    with mailbox(messages=messages, odd_replies=True) as box:
        index = _Index(box)
        index.passes(2)
        assert len(index.sent) == 3
        for name, content in index.contents.items():
            assert f"Body {name[1]}".encode() in content


def test_a_message_over_the_limit_is_said_and_not_read() -> None:
    with mailbox(messages={1: mail("Big", "x" * 5000, message_id="1@x")}) as box:
        source = ImapSource(box.settings())
        scan = _scan(source, 1000)
        assert scan.files == {} and not scan.incomplete
        assert "MAX_UPLOAD_BYTES" in scan.problems[0]
        assert source.present_names(keep_paths=False) is not None
        # One that says it is smaller than it is isn't read past the limit either.
        (state,) = _scan(source).files.values()
        with pytest.raises(MailboxError, match="larger"):
            source.read(state, 1000)


def test_a_refused_sign_in_isnt_repeated_at_every_pass_and_says_no_account(
    caplog: pytest.LogCaptureFixture,
) -> None:
    with mailbox(password="other") as box, caplog.at_level(logging.DEBUG):
        index = _Index(box)
        index.passes(5)
        assert box.connections == 1
        said = caplog.text + str(index.watcher.status()) + str(check_mailbox(box.settings()))
    assert "sign-in refused" in said
    assert USER not in said and "reader" not in said and PASSWORD not in said


def test_a_server_without_plain_gets_a_quoted_login() -> None:
    with mailbox(capabilities="IMAP4rev1", password='p"ss \\word') as box:
        config = box.settings(imap_password='p"ss \\word')
        assert check_mailbox(config) is None
        assert "ASCII" in (check_mailbox(box.settings()) or "")
        box.capabilities = "IMAP4rev1 LOGINDISABLED"
        assert "takes no password" in (check_mailbox(config) or "")


def test_a_folder_name_goes_out_as_mailbox_names_are_written() -> None:
    assert folder_argument("INBOX/R&D") == '"INBOX/R&-D"'
    assert folder_argument("Entwürfe") == '"Entw&APw-rfe"'
    assert folder_argument("台北") == '"&U,BTFw-"'
    assert folder_argument('a"b\\c') == '"a\\"b\\\\c"'
    with mailbox(folder="Entw&APw-rfe") as box:
        assert check_mailbox(box.settings(imap_folder="Entwürfe")) is None
        assert "IMAP_FOLDER" in (check_mailbox(box.settings()) or "")


def test_arrival_times_dont_depend_on_this_machine() -> None:
    assert arrival_time("17-Jul-1996 02:44:25 -0700") == 837596665.0
    assert arrival_time(" 1-Jan-2026 00:00:00 +0000") == 1767225600.0
    assert arrival_time("yesterday") is None and arrival_time("31-Feb-2026 00:00:00 +0000") is None


def test_an_unencrypted_server_is_refused_unless_allowed() -> None:
    with mailbox() as box:
        said = check_mailbox(box.settings(imap_security="starttls"))
        assert said is not None and not any("AUTHENTICATE" in c for c in box.commands)


def test_the_servers_certificate_is_checked(monkeypatch: pytest.MonkeyPatch) -> None:
    asked: list[ssl.SSLContext] = []

    def connect(*_args: object, ssl_context: ssl.SSLContext, **_more: object) -> None:
        asked.append(ssl_context)
        raise ssl.SSLCertVerificationError("self-signed")

    monkeypatch.setattr("api.imap_source.imaplib.IMAP4_SSL", connect)
    said = check_mailbox(Mailbox().settings(imap_port=993, imap_security="tls"))
    assert said is not None and "certificate" in said
    assert asked[0].verify_mode == ssl.CERT_REQUIRED and asked[0].check_hostname


def test_another_account_on_the_same_server_owns_its_own_documents() -> None:
    first, second = (
        ImapSource(Mailbox(port=993).settings(imap_user=user)) for user in (USER, "b@mail.example")
    )
    assert first.label == second.label == "imap://127.0.0.1/INBOX"
    assert first.owner != second.owner and "reader" not in first.owner


@pytest.mark.parametrize(
    ("more", "said"),
    [
        ({"imap_host": "imaps://mail.example"}, "host name alone"),
        ({"imap_host": "me@mail.example"}, "host name alone"),
        ({"imap_password": ""}, "needs IMAP_USER and IMAP_PASSWORD"),
        ({"imap_folder": "a\r\nb"}, "IMAP_FOLDER"),
    ],
)
def test_settings_that_cant_work_stop_startup_without_showing_the_account(
    more: dict[str, str], said: str
) -> None:
    with pytest.raises(ValidationError, match=said) as caught:
        Mailbox(port=993).settings(**more)
    assert USER not in str(caught.value) and PASSWORD not in str(caught.value)


def test_each_workspace_is_fed_by_one_source() -> None:
    settings = Mailbox(port=993).settings(imap_workspace="mail")
    assert watched_workspaces(settings) == {"mail"}
    check_source_workspaces(settings.model_copy(update={"s3_bucket": "b"}))
    with pytest.raises(RuntimeError, match="IMAP_HOST and S3_BUCKET both feed the mail"):
        check_source_workspaces(
            settings.model_copy(update={"s3_bucket": "b", "s3_workspace": "mail"})
        )


def _mail_warnings(**settings: object) -> list[str]:
    config = Mailbox(port=993).settings(**settings)
    found = diagnose(config, check_mailbox=lambda _s: None, ollama_models=lambda _s: None)
    return [f.message for f in found if f.subject == "IMAP_WORKSPACE"]


def test_doctor_says_when_everyone_can_read_the_mail(tmp_path: object) -> None:
    from pathlib import Path

    from api.keys import key_table

    assert "no key is asked for" in _mail_warnings()[0]
    assert "everyone with a key" in _mail_warnings(api_key="k" * 40)[0]
    keys = Path(str(tmp_path)) / "keys.toml"
    keys.write_text(key_table("sales", "s" * 40, "read", ["sales"]))
    limited = {"api_keys_file": str(keys), "workspaces_enabled": True}
    assert _mail_warnings(**limited, imap_workspace="mail") == []
    assert _mail_warnings(**limited, imap_workspace="sales") != []


def test_doctor_says_why_the_mailbox_cant_be_read() -> None:
    config = Mailbox(port=993).settings()
    found = diagnose(
        config, check_mailbox=lambda _s: "no such folder", ollama_models=lambda _s: None
    )
    assert any(f.subject == "IMAP_HOST" and "no such folder" in f.message for f in found)


def test_no_mailbox_no_word_of_it() -> None:
    found = diagnose(make_test_settings(), ollama_models=lambda _s: None)
    assert not any(f.subject.startswith("IMAP") for f in found)
    assert Mail(b"").arrived
