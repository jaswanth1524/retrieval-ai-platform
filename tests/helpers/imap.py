"""A small IMAP server on a free port of this machine, for Python's own ``imaplib`` to talk
to: one account, one folder, and a record of every command."""

from __future__ import annotations

import base64
import datetime as dt
import re
import socketserver
import threading
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field
from typing import Any

from api.settings import AppSettings
from tests.factories import make_test_settings

USER = "reader@mail.example"
PASSWORD = 'p"ss \\wörd'
_MONTHS = "Jan Feb Mar Apr May Jun Jul Aug Sep Oct Nov Dec".split()


@dataclass
class Mail:
    content: bytes
    arrived: str = "17-Jul-2026 02:44:25 +0200"
    deleted: bool = False


def mail(subject: str, body: str = "Hello.", *, message_id: str | None = None, **more: Any) -> Mail:
    text = (
        f"Subject: {subject}\r\nFrom: Ann <ann@mail.example>\r\n"
        "Date: Fri, 17 Jul 2026 02:44:20 +0200\r\n"
    )
    if message_id:
        text = f"Message-ID: <{message_id}>\r\n{text}"
    return Mail(f"{text}\r\n{body}\r\n".encode(), **more)


@dataclass
class Mailbox:
    folder: str = "INBOX"
    messages: dict[int, Mail] = field(default_factory=dict)
    validity: int = 7
    capabilities: str = "IMAP4rev1 AUTH=PLAIN"
    password: str = PASSWORD
    # Connections closed without an answer at a body's FETCH, this many times.
    drops: int = 0
    # Attributes after the literal, and a line nobody asked for, as some servers send.
    odd_replies: bool = False
    commands: list[str] = field(default_factory=list)
    connections: int = 0
    port: int = 0

    def settings(self, **more: Any) -> AppSettings:
        return make_test_settings(
            **{
                "imap_host": "127.0.0.1",
                "imap_port": self.port,
                "imap_security": "none",
                "imap_user": USER,
                "imap_password": PASSWORD,
                "imap_since_days": 0,
                **more,
            }
        )


class _Handler(socketserver.StreamRequestHandler):
    def say(self, line: bytes) -> None:
        self.wfile.write(line + b"\r\n")

    def handle(self) -> None:
        box: Mailbox = self.server.box  # type: ignore[attr-defined]
        box.connections += 1
        self.say(b"* OK ready")
        while line := self.rfile.readline():
            tag, _, command = line.decode("utf-8").rstrip("\r\n").partition(" ")
            word = command.upper()
            if not word.startswith("LOGIN"):
                box.commands.append(command)
            if word == "CAPABILITY":
                self.say(f"* CAPABILITY {box.capabilities}".encode())
            elif word == "AUTHENTICATE PLAIN":
                self.say(b"+ ")
                _, user, password = base64.b64decode(self.rfile.readline()).decode().split("\0")
                if (user, password) != (USER, box.password):
                    self.say(f"{tag} NO [AUTHENTICATIONFAILED] {user} is unknown".encode())
                    continue
            elif word.startswith("LOGIN"):
                secret = box.password.replace("\\", "\\\\").replace('"', '\\"')
                if command != f'LOGIN "{USER}" "{secret}"':
                    self.say(f"{tag} NO no {command}".encode())
                    continue
            elif word.startswith(("EXAMINE", "SELECT")):
                if command.partition(" ")[2] != f'"{box.folder}"':
                    self.say(f"{tag} NO no such folder".encode())
                    continue
                self.say(f"* {len(box.messages)} EXISTS".encode())
                self.say(f"* OK [UIDVALIDITY {box.validity}] valid".encode())
            elif word.startswith("UID SEARCH"):
                since = re.search(r"SINCE (\d+)-(\w+)-(\d+)", command)
                found = [
                    str(uid)
                    for uid, m in box.messages.items()
                    if not (m.deleted and "UNDELETED" in word)
                    and (since is None or _day(m.arrived) >= _day(since[0][6:]))
                ]
                self.say(("* SEARCH " + " ".join(found)).encode())
            elif word.startswith("UID FETCH"):
                if not self.fetch(box, command):
                    return
            elif word == "LOGOUT":
                self.say(b"* BYE")
                self.say(f"{tag} OK".encode())
                return
            self.say(f"{tag} OK done".encode())

    def fetch(self, box: Mailbox, command: str) -> bool:
        uids = [int(uid) for uid in command.split()[2].split(",")]
        whole = re.search(r"BODY\.PEEK\[\]<0\.(\d+)>", command)
        if whole and box.drops:
            box.drops -= 1
            return False
        for uid in uids:
            if (m := box.messages.get(uid)) is None:
                continue
            if whole:
                part, literal = "BODY[]<0>", m.content[: int(whole[1])]
            else:
                part, literal = "BODY[HEADER.FIELDS (X)]", m.content.partition(b"\r\n\r\n")[0]
                literal += b"\r\n\r\n"
            facts = f'UID {uid} RFC822.SIZE {len(m.content)} INTERNALDATE "{m.arrived}"'
            size = f"{part} {{{len(literal)}}}"
            if box.odd_replies:
                self.say(f"* {uid} FETCH (FLAGS (\\Seen))".encode())
                self.say(f"* {uid} FETCH ({size}".encode())
                self.say(literal + f" {facts})".encode())
            else:
                self.say(f"* {uid} FETCH ({facts} {size}".encode())
                self.say(literal + b")")
        return True


def _day(text: str) -> dt.date:
    day, month, year = text.split()[0].split("-")
    return dt.date(int(year), _MONTHS.index(month) + 1, int(day))


@contextmanager
def mailbox(**more: Any) -> Iterator[Mailbox]:
    box = Mailbox(**more)
    with socketserver.ThreadingTCPServer(("127.0.0.1", 0), _Handler) as server:
        server.daemon_threads = True
        server.box = box  # type: ignore[attr-defined]
        box.port = server.server_address[1]
        threading.Thread(target=server.serve_forever, args=(0.05,), daemon=True).start()
        try:
            yield box
        finally:
            server.shutdown()
