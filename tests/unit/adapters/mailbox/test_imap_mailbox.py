"""The read-only IMAP client: only the allowed commands, caps, typed failures, no secret leaked."""

import imaplib
import ssl
from datetime import date
from typing import Any

import pytest
from pydantic import SecretStr

from propulse.adapters.mailbox import imap as imap_module
from propulse.adapters.mailbox.imap import (
    MAX_MESSAGE_BYTES,
    MAX_MESSAGES,
    ImapMailbox,
    imap_date,
    quoted,
    tls_connect,
)
from propulse.ports.errors import MailboxAuthFailed, MailboxConfigRejected, MailboxUnavailable
from tests.unit.adapters.mailbox.fake_imap import (
    ALLOWED,
    PASSWORD,
    USER,
    FakeImapServer,
    fixture,
)

ALERTS = "jobalerts-noreply@linkedin.com"
SIMILAR = "jobs-noreply@linkedin.com"
SENDERS = (ALERTS, SIMILAR)
SINCE = date(2026, 9, 20)


def _mailbox(
    server: FakeImapServer,
    *,
    user: str | None = USER,
    password: str | None = PASSWORD,
    folder: str = "INBOX",
) -> ImapMailbox:
    return ImapMailbox(
        folder=folder,
        senders=SENDERS,
        user=user,
        password=None if password is None else SecretStr(password),
        connect=server.connect,
    )


def _server() -> FakeImapServer:
    server = FakeImapServer()
    server.add(fixture("alert_fr_digest_b.eml"), sender=ALERTS, received=date(2026, 9, 21))
    server.add(fixture("similar_fr_digest.eml"), sender=SIMILAR, received=date(2026, 9, 24))
    server.add(fixture("not_linkedin.eml"), sender="newsletter@example.test", received=SINCE)
    server.add(fixture("alert_fr_digest_a.eml"), sender=ALERTS, received=date(2026, 9, 10))
    return server


def _pairs(server: FakeImapServer, name: str) -> list[str]:
    return [
        args
        for command, args in zip(server.commands, server.arguments, strict=True)
        if command == name
    ]


def test_imap_date_is_locale_free() -> None:
    assert imap_date(date(2026, 9, 4)) == "04-Sep-2026"
    assert imap_date(date(2027, 1, 31)) == "31-Jan-2027"


def test_quoted_escapes_backslash_and_quote() -> None:
    assert quoted("INBOX") == '"INBOX"'
    assert quoted('a"b\\c') == '"a\\"b\\\\c"'


def test_a_fetch_sends_only_the_read_only_commands_and_peeks() -> None:
    server = _server()

    fetched = _mailbox(server).fetch(SINCE)

    assert server.violations == []
    assert set(server.commands) <= ALLOWED
    assert server.commands == [
        "CAPABILITY",
        "LOGIN",
        "EXAMINE",  # imaplib's select(readonly=True)
        "UID SEARCH",
        "UID SEARCH",
        "UID FETCH",  # the sizes, in one batch
        "UID FETCH",
        "UID FETCH",
        "LOGOUT",
    ]
    fetches = _pairs(server, "UID FETCH")
    assert fetches[0] == "1,2 (RFC822.SIZE)"
    assert all(args.endswith("(BODY.PEEK[])") for args in fetches[1:])
    assert fetched.messages == (server.messages[0].raw, server.messages[1].raw)
    assert (fetched.oversize, fetched.beyond_cap) == (0, 0)
    assert all(not message.flags for message in server.messages)


def test_the_search_is_one_per_sender_since_the_date() -> None:
    server = _server()

    _mailbox(server).fetch(SINCE)

    assert _pairs(server, "UID SEARCH") == [
        f'FROM "{ALERTS}" SINCE 20-Sep-2026',
        f'FROM "{SIMILAR}" SINCE 20-Sep-2026',
    ]


def test_the_folder_is_sent_quoted() -> None:
    server = FakeImapServer(folder="[Gmail]/All Mail")
    server.add(fixture("alert_en.eml"), sender=ALERTS, received=SINCE)

    fetched = _mailbox(server, folder="[Gmail]/All Mail").fetch(SINCE)

    assert len(fetched.messages) == 1
    assert _pairs(server, "EXAMINE") == ['"[Gmail]/All Mail"']
    assert server.selected == ["[Gmail]/All Mail"]
    assert server.violations == []


def test_an_oversize_message_is_skipped_and_counted() -> None:
    server = FakeImapServer()
    big = server.add(fixture("alert_en.eml"), sender=ALERTS, received=SINCE)
    big.size = MAX_MESSAGE_BYTES + 1
    server.add(fixture("alert_fr_variant.eml"), sender=ALERTS, received=SINCE)

    fetched = _mailbox(server).fetch(SINCE)

    assert fetched.messages == (server.messages[1].raw,)
    assert fetched.oversize == 1
    assert _pairs(server, "UID FETCH")[1:] == ["2 (BODY.PEEK[])"]


def test_a_message_missing_from_the_size_answer_is_skipped_as_oversize() -> None:
    server = FakeImapServer()
    unknown = server.add(fixture("alert_en.eml"), sender=ALERTS, received=SINCE)
    unknown.size_reported = False
    server.add(fixture("alert_fr_variant.eml"), sender=ALERTS, received=SINCE)

    fetched = _mailbox(server).fetch(SINCE)

    assert fetched.messages == (server.messages[1].raw,)
    assert fetched.oversize == 1
    assert _pairs(server, "UID FETCH")[1:] == ["2 (BODY.PEEK[])"]  # never fetched whole


def test_a_fetch_answer_without_a_body_is_counted() -> None:
    server = FakeImapServer()
    empty = server.add(fixture("alert_en.eml"), sender=ALERTS, received=SINCE)
    empty.bodiless = True
    server.add(fixture("alert_fr_variant.eml"), sender=ALERTS, received=SINCE)

    fetched = _mailbox(server).fetch(SINCE)

    assert fetched.messages == (server.messages[1].raw,)
    assert (fetched.bodiless, fetched.oversize) == (1, 0)
    assert server.violations == []


def test_at_most_the_newest_messages_are_read() -> None:
    server = FakeImapServer()
    for _ in range(MAX_MESSAGES + 3):
        server.add(b"From: x\r\n\r\nx", sender=ALERTS, received=SINCE)

    fetched = _mailbox(server).fetch(SINCE)

    assert len(fetched.messages) == MAX_MESSAGES
    assert fetched.beyond_cap == 3
    bodies = [args for args in _pairs(server, "UID FETCH") if args.endswith("(BODY.PEEK[])")]
    assert bodies[0] == "4 (BODY.PEEK[])"  # the three oldest are left for a later run
    assert bodies[-1] == f"{MAX_MESSAGES + 3} (BODY.PEEK[])"


def test_a_uid_found_by_two_senders_is_fetched_once() -> None:
    server = FakeImapServer()
    server.add(fixture("alert_en.eml"), sender=ALERTS, received=SINCE)
    mailbox = ImapMailbox(
        folder="INBOX",
        senders=(ALERTS, ALERTS),
        user=USER,
        password=SecretStr(PASSWORD),
        connect=server.connect,
    )

    assert len(mailbox.fetch(SINCE).messages) == 1
    assert server.commands.count("UID SEARCH") == 1
    assert _pairs(server, "UID FETCH") == ["1 (RFC822.SIZE)", "1 (BODY.PEEK[])"]


def test_an_empty_folder_reads_nothing() -> None:
    server = FakeImapServer()

    assert _mailbox(server).fetch(SINCE).messages == ()
    assert "UID FETCH" not in server.commands


@pytest.mark.parametrize(
    ("user", "password"), [(None, PASSWORD), (USER, None), ("  ", "x"), (USER, "   ")]
)
def test_without_credentials_it_is_unconfigured_and_connects_nowhere(
    user: str | None, password: str | None
) -> None:
    server = FakeImapServer()
    mailbox = _mailbox(server, user=user, password=password)

    assert not mailbox.is_configured()
    with pytest.raises(MailboxUnavailable):
        mailbox.fetch(SINCE)
    assert server.connections == 0


def test_a_refused_login_is_auth_failed_and_never_names_the_password() -> None:
    server = _server()
    wrong = "wrongpasswordxyz"

    with pytest.raises(MailboxAuthFailed) as raised:
        _mailbox(server, password=wrong).fetch(SINCE)

    assert wrong not in str(raised.value)
    assert USER not in str(raised.value)
    assert raised.value.__cause__ is None
    assert server.commands == ["CAPABILITY", "LOGIN", "LOGOUT"]


@pytest.mark.parametrize(
    ("user", "password"), [("camille.märtin@example.test", PASSWORD), (USER, "pässword")]
)
def test_a_login_imap_cannot_carry_is_auth_failed(user: str, password: str) -> None:
    with pytest.raises(MailboxAuthFailed) as raised:
        _mailbox(_server(), user=user, password=password).fetch(SINCE)

    assert password not in str(raised.value)


def test_a_non_ascii_value_elsewhere_is_unavailable() -> None:
    with pytest.raises(MailboxUnavailable):
        _mailbox(_server(), folder="Boîte").fetch(SINCE)


@pytest.mark.parametrize(
    "error", [OSError("refused"), TimeoutError("timed out"), ssl.SSLError("bad certificate")]
)
def test_an_unreachable_server_is_unavailable(error: OSError) -> None:
    def connect() -> imaplib.IMAP4:
        raise error

    mailbox = ImapMailbox(
        folder="INBOX", senders=SENDERS, user=USER, password=SecretStr(PASSWORD), connect=connect
    )

    with pytest.raises(MailboxUnavailable) as raised:
        mailbox.fetch(SINCE)
    assert PASSWORD not in str(raised.value)


def test_a_protocol_error_on_connect_is_unavailable() -> None:
    def connect() -> imaplib.IMAP4:
        raise imaplib.IMAP4.error("server not IMAP4 compliant")

    mailbox = ImapMailbox(
        folder="INBOX", senders=SENDERS, user=USER, password=SecretStr(PASSWORD), connect=connect
    )

    with pytest.raises(MailboxUnavailable):
        mailbox.fetch(SINCE)


@pytest.mark.parametrize("drop_on", ["LOGIN", "EXAMINE", "UID SEARCH", "UID FETCH"])
def test_a_connection_dropped_mid_run_is_unavailable(drop_on: str) -> None:
    server = _server()
    server.drop_on = drop_on

    with pytest.raises(MailboxUnavailable):
        _mailbox(server).fetch(SINCE)
    assert server.violations == []


def test_a_missing_folder_is_a_config_rejection() -> None:
    server = _server()
    server.folder = "Alerts"

    with pytest.raises(MailboxConfigRejected):
        _mailbox(server).fetch(SINCE)


@pytest.mark.parametrize("refused", ["UID SEARCH", "UID FETCH"])
def test_a_refused_search_or_fetch_is_a_config_rejection(refused: str) -> None:
    server = _server()
    server.refuse = refused

    with pytest.raises(MailboxConfigRejected):
        _mailbox(server).fetch(SINCE)


class _Refusing:
    """A client whose body fetch answers NO, whose BAD raises, and whose logout fails."""

    def __init__(self, refuse: str) -> None:
        self.refuse = refuse
        self.logged_out = False

    def login(self, user: str, password: str) -> tuple[str, list[bytes]]:
        return "OK", [b""]

    def select(self, folder: str, readonly: bool = False) -> tuple[str, list[bytes]]:
        assert readonly
        return "OK", [b"1"]

    def uid(self, command: str, *args: str) -> tuple[str, list[Any]]:
        if command == "SEARCH":
            return "OK", [b"7"]
        if args[-1] == "(RFC822.SIZE)":
            return "OK", [b"7 (UID 7 RFC822.SIZE 3)"]
        if self.refuse == "BAD":
            raise imaplib.IMAP4.error("BAD command")
        return "NO", [b"refused"]

    def logout(self) -> tuple[str, list[bytes]]:
        raise OSError("already closed")

    def shutdown(self) -> None:
        self.logged_out = True


@pytest.mark.parametrize("refuse", ["NO", "BAD"])
def test_a_refused_body_fetch_is_a_config_rejection(refuse: str) -> None:
    client = _Refusing(refuse)
    mailbox = ImapMailbox(
        folder="INBOX",
        senders=(ALERTS,),
        user=USER,
        password=SecretStr(PASSWORD),
        connect=lambda: client,  # type: ignore[arg-type,return-value]
    )

    with pytest.raises(MailboxConfigRejected):
        mailbox.fetch(SINCE)
    assert client.logged_out  # the failed logout fell back to closing the socket


def test_tls_connect_uses_a_verified_context_and_a_timeout(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    seen: dict[str, Any] = {}

    def fake_ssl(host: str, port: int, *, ssl_context: ssl.SSLContext, timeout: float) -> str:
        seen.update(host=host, port=port, context=ssl_context, timeout=timeout)
        return "client"

    monkeypatch.setattr(imap_module.imaplib, "IMAP4_SSL", fake_ssl)

    assert tls_connect("imap.gmail.com", 993)() == "client"  # type: ignore[comparison-overlap]
    context = seen["context"]
    assert context.verify_mode == ssl.CERT_REQUIRED
    assert context.check_hostname
    assert (seen["host"], seen["port"], seen["timeout"]) == ("imap.gmail.com", 993, 30.0)
