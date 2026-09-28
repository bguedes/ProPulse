"""An in-memory IMAP server behind a real ``imaplib.IMAP4`` client: no socket, no network.

:class:`FakeImapServer` holds the messages and records every command the client sends, by
name. It answers only the read-only commands the Watcher may send; anything else is recorded
as a violation and refused, so a test asserting ``server.violations == []`` fails on it.
"""

import imaplib
import re
from dataclasses import dataclass, field
from datetime import date
from pathlib import Path

ALLOWED: frozenset[str] = frozenset(
    {"CAPABILITY", "LOGIN", "EXAMINE", "UID SEARCH", "UID FETCH", "LOGOUT"}
)
"""What the Watcher may send; CAPABILITY is imaplib's own handshake on connecting."""
FIXTURES = Path(__file__).resolve().parents[3] / "fixtures" / "mailbox"
USER = "camille.martin@example.test"
PASSWORD = "abcdefghijklmnop"  # a Google app password: 16 letters
_SEARCH = re.compile(r'FROM "(?P<sender>[^"]+)" SINCE (?P<since>\S+)')
_MONTHS = ("Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec")


def fixture(name: str) -> bytes:
    """The raw bytes of one ``tests/fixtures/mailbox`` e-mail."""
    return (FIXTURES / name).read_bytes()


def _imap_day(value: str) -> date:
    day, month, year = value.split("-")
    return date(int(year), _MONTHS.index(month) + 1, int(day))


@dataclass
class StoredMessage:
    """One message in the fake folder."""

    uid: int
    sender: str
    received: date
    raw: bytes
    flags: set[str] = field(default_factory=set)
    size: int | None = None
    """The size the server reports; the raw length when ``None``."""
    size_reported: bool = True
    """``False``: the size answer leaves this message out, as a partial answer would."""
    bodiless: bool = False
    """``True``: its body fetch answers without a literal."""


@dataclass
class FakeImapServer:
    """The folder, the credentials it accepts, and every command it received."""

    messages: list[StoredMessage] = field(default_factory=list)
    user: str = USER
    password: str = PASSWORD
    folder: str = "INBOX"
    commands: list[str] = field(default_factory=list)
    arguments: list[str] = field(default_factory=list)
    violations: list[str] = field(default_factory=list)
    drop_on: str | None = None
    """A command name after which the connection drops, as a broken socket would."""
    connections: int = 0
    refuse: str | None = None
    """A command name the server answers NO to, as for a folder or search it refuses."""
    selected: list[str] = field(default_factory=list)

    def add(self, raw: bytes, *, sender: str, received: date) -> StoredMessage:
        """Store ``raw`` as the next UID."""
        message = StoredMessage(len(self.messages) + 1, sender, received, raw)
        self.messages.append(message)
        return message

    def connect(self) -> imaplib.IMAP4:
        """A client connected to this server; the ``connect`` the adapter takes."""
        self.connections += 1
        return FakeImap(self)

    def handle(self, line: bytes) -> bytes | None:
        """Answer one command line; ``None`` drops the connection."""
        text = line.decode("utf-8").rstrip("\r\n")
        tag, _, rest = text.partition(" ")
        name, _, args = rest.partition(" ")
        if name.upper() == "UID":
            sub, _, args = args.partition(" ")
            name = f"UID {sub.upper()}"
        name = name.upper()
        self.commands.append(name)
        self.arguments.append(args)
        if name not in ALLOWED:
            self.violations.append(name)
            return f"{tag} BAD {name} is not allowed here\r\n".encode()
        if self.drop_on == name:
            return None
        if self.refuse == name:
            return f"{tag} NO {name} refused\r\n".encode()
        return self._answer(tag, name, args)

    def _answer(self, tag: str, name: str, args: str) -> bytes:
        ok = f"{tag} OK {name} completed\r\n".encode()
        if name == "CAPABILITY":
            return b"* CAPABILITY IMAP4rev1 AUTH=PLAIN\r\n" + ok
        if name == "LOGIN":
            if args != f'{self.user} "{self.password}"':
                return f"{tag} NO [AUTHENTICATIONFAILED] Invalid credentials\r\n".encode()
            return ok
        if name == "EXAMINE":
            if not (args.startswith('"') and args.endswith('"')):
                self.violations.append(f"EXAMINE {args}")  # the folder must be quoted
            folder = args[1:-1].replace('\\"', '"').replace("\\\\", "\\")
            self.selected.append(folder)
            if folder != self.folder:
                return f"{tag} NO no such folder\r\n".encode()
            return f"* {len(self.messages)} EXISTS\r\n".encode() + (
                f"{tag} OK [READ-ONLY] EXAMINE completed\r\n".encode()
            )
        if name == "UID SEARCH":
            return self._search(args) + ok
        if name == "UID FETCH":
            return self._fetch(tag, args)
        return b"* BYE logging out\r\n" + ok

    def _search(self, args: str) -> bytes:
        found = _SEARCH.fullmatch(args)
        if found is None:
            self.violations.append(f"UID SEARCH {args}")
            return b"* SEARCH\r\n"
        since = _imap_day(found["since"])
        uids = [
            str(message.uid)
            for message in self.messages
            if message.sender == found["sender"] and message.received >= since
        ]
        return f"* SEARCH {' '.join(uids)}\r\n".rstrip().encode() + b"\r\n"

    def _fetch(self, tag: str, args: str) -> bytes:
        uid, _, items = args.partition(" ")
        if items == "(RFC822.SIZE)":
            return self._sizes(tag, uid)
        if items != "(BODY.PEEK[])":
            self.violations.append(f"UID FETCH {items}")  # BODY[] would mark it read
            return f"{tag} BAD only BODY.PEEK[] is allowed\r\n".encode()
        message = next(item for item in self.messages if item.uid == int(uid))
        if message.bodiless:
            line = f"* {message.uid} FETCH (UID {message.uid} FLAGS ())\r\n"
            return line.encode() + f"{tag} OK FETCH completed\r\n".encode()
        head = f"* {message.uid} FETCH (UID {message.uid} BODY[] {{{len(message.raw)}}}\r\n"
        return head.encode() + message.raw + b")\r\n" + f"{tag} OK FETCH completed\r\n".encode()

    def _sizes(self, tag: str, uids: str) -> bytes:
        wanted = {int(uid) for uid in uids.split(",")}
        lines = [
            f"* {m.uid} FETCH (UID {m.uid} RFC822.SIZE {len(m.raw) if m.size is None else m.size})"
            for m in self.messages
            if m.uid in wanted and m.size_reported
        ]
        return "".join(f"{line}\r\n" for line in lines).encode() + (
            f"{tag} OK FETCH completed\r\n".encode()
        )


class FakeImap(imaplib.IMAP4):
    """A real ``imaplib`` client whose socket is the fake server."""

    def __init__(self, server: FakeImapServer) -> None:
        self._server = server
        self._pending = bytearray()
        self._dropped = False
        super().__init__("imap.fake.test", 993)

    def open(self, host: str = "", port: int = 993, timeout: float | None = None) -> None:
        self.host = host
        self.port = port
        self._pending.extend(b"* OK fake IMAP ready\r\n")

    def send(self, data: bytes) -> None:
        if self._dropped:
            raise OSError("the connection is closed")
        answer = self._server.handle(data)
        if answer is None:
            self._dropped = True
            return
        self._pending.extend(answer)

    def readline(self) -> bytes:
        end = self._pending.find(b"\n")
        if end < 0:
            return b""  # imaplib reads this as a dropped connection
        line = bytes(self._pending[: end + 1])
        del self._pending[: end + 1]
        return line

    def read(self, size: int) -> bytes:
        data = bytes(self._pending[:size])
        del self._pending[:size]
        return data

    def shutdown(self) -> None:
        self._dropped = True
