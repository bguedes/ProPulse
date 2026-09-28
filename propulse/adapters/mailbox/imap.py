"""The read-only IMAP client of the job-alert mailbox (story 2.3, ADR-0003).

:class:`ImapMailbox` implements :class:`propulse.ports.mailbox.MailboxPort` over
``imaplib.IMAP4_SSL``, with a verified default SSL context and a timeout. The only commands it
sends are ``LOGIN``, ``SELECT`` with ``readonly=True`` (which ``imaplib`` sends as ``EXAMINE``;
the folder is sent double-quoted), ``UID SEARCH FROM <sender> SINCE <date>`` (one per sender),
one ``UID FETCH <uids> (RFC822.SIZE)``, then ``UID FETCH <uid> (BODY.PEEK[])`` per message, and
``LOGOUT``; ``imaplib`` itself asks for ``CAPABILITY`` on connecting. It never sends ``STORE``,
``COPY``, ``MOVE``, ``EXPUNGE``, ``DELETE`` or ``APPEND``, and nothing goes over SMTP: a
message's read state and flags are never changed.

At most :data:`MAX_MESSAGES` messages are read per run, the newest; older ones are skipped for
good, not read by a later run, since the next run's window starts from this run. A message over
:data:`MAX_MESSAGE_BYTES`, or whose size the server did not report, is skipped; so is a
message whose fetch brought back no body. All three are counted.

A connection, TLS, timeout or protocol failure raises :class:`MailboxUnavailable`; a refused
login (or an address or password IMAP cannot carry) raises :class:`MailboxAuthFailed`; a NO or
BAD reply to the folder, a search or a fetch raises :class:`MailboxConfigRejected`. No message
carries the address, the password or the server's own text.
"""

import contextlib
import imaplib
import re
import ssl
from collections.abc import Callable, Sequence
from datetime import date
from typing import Final

from pydantic import SecretStr

from propulse.domain.watcher import MailboxFetch
from propulse.ports.errors import MailboxAuthFailed, MailboxConfigRejected, MailboxUnavailable
from propulse.ports.mailbox import MailboxPort

TIMEOUT_S: Final = 30.0
MAX_MESSAGES: Final = 200
MAX_MESSAGE_BYTES: Final = 2 * 1024 * 1024
OK: Final = "OK"
FETCH_ITEMS: Final = "(BODY.PEEK[])"
SIZE_ITEMS: Final = "(RFC822.SIZE)"
MONTHS: Final = ("Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec")
_UID: Final = re.compile(rb"\d+")
_UID_ITEM: Final = re.compile(rb"UID (\d+)")
_SIZE_ITEM: Final = re.compile(rb"RFC822\.SIZE (\d+)")
_UNREACHABLE: Final = "the mailbox could not be reached"
_AUTH_FAILED: Final = "the mailbox refused the login"
_FOLDER_FAILED: Final = "the mailbox folder could not be opened read-only"
_SEARCH_FAILED: Final = "the mailbox search failed"
_FETCH_FAILED: Final = "a message could not be fetched"
_REFUSED: Final = "the mailbox refused a command"
_NOT_CONFIGURED: Final = "no mailbox credentials reached ProPulse"

type Connect = Callable[[], imaplib.IMAP4]


def imap_date(day: date) -> str:
    """``day`` as IMAP writes it, ``24-Sep-2026``, whatever the locale."""
    return f"{day.day:02d}-{MONTHS[day.month - 1]}-{day.year:04d}"


def quoted(value: str) -> str:
    """``value`` as an IMAP quoted string: in double quotes, backslash and quote escaped."""
    escaped = value.replace("\\", "\\\\").replace('"', '\\"')
    return f'"{escaped}"'


def tls_connect(host: str, port: int, timeout_s: float = TIMEOUT_S) -> Connect:
    """Connect over TLS with a verified default context: certificate and host name checked."""

    def connect() -> imaplib.IMAP4:
        context = ssl.create_default_context()
        return imaplib.IMAP4_SSL(host, port, ssl_context=context, timeout=timeout_s)

    return connect


def _messages(data: Sequence[object]) -> list[bytes]:
    """The message bodies in a ``UID FETCH`` answer: the literal of each tuple part."""
    return [
        part[1]
        for part in data
        if isinstance(part, tuple) and len(part) == 2 and isinstance(part[1], bytes)
    ]


def _sizes(data: Sequence[object]) -> dict[str, int]:
    """UID to size, from a ``UID FETCH (RFC822.SIZE)`` answer."""
    sizes: dict[str, int] = {}
    for part in data:
        line = part[0] if isinstance(part, tuple) else part
        if not isinstance(line, bytes):
            continue
        uid, size = _UID_ITEM.search(line), _SIZE_ITEM.search(line)
        if uid is not None and size is not None:
            sizes[uid.group(1).decode("ascii")] = int(size.group(1))
    return sizes


def _fits(size: int | None) -> bool:
    """A reported size within :data:`MAX_MESSAGE_BYTES`; an unknown size counts as oversize."""
    return size is not None and size <= MAX_MESSAGE_BYTES


class ImapMailbox:
    """Reads the alert e-mails of one IMAP folder, read-only."""

    def __init__(
        self,
        *,
        folder: str,
        senders: Sequence[str],
        user: str | None,
        password: SecretStr | None,
        connect: Connect,
    ) -> None:
        """Bind the mailbox.

        Args:
            folder: The folder read.
            senders: The alert senders searched, each once.
            user: The address, or ``None``.
            password: The app password, or ``None``.
            connect: Opens one connection; :func:`tls_connect` in production.
        """
        self._folder = folder
        self._senders = tuple(dict.fromkeys(senders))
        self._user = (user or "").strip()
        self._password = password
        self._connect = connect

    def is_configured(self) -> bool:
        """Whether both an address and a password reached this process."""
        secret = "" if self._password is None else self._password.get_secret_value()
        return bool(self._user) and bool(secret.strip())

    def fetch(self, since: date) -> MailboxFetch:
        """The newest messages from a configured sender received on or after ``since``.

        Raises:
            MailboxUnavailable: Not configured, unreachable, TLS or timeout failure, or the
                connection broke.
            MailboxAuthFailed: The login was refused.
            MailboxConfigRejected: The folder, a search or a fetch was refused.
        """
        if not self.is_configured() or self._password is None:
            raise MailboxUnavailable(_NOT_CONFIGURED)
        try:
            client = self._connect()
        except (OSError, imaplib.IMAP4.error):  # ssl.SSLError and TimeoutError are OSErrors
            raise MailboxUnavailable(_UNREACHABLE) from None
        try:
            return self._read(client, self._password, since)
        except (OSError, imaplib.IMAP4.abort, UnicodeEncodeError):  # the connection broke
            raise MailboxUnavailable(_UNREACHABLE) from None
        except imaplib.IMAP4.error:  # a BAD reply: the server refused what was asked
            raise MailboxConfigRejected(_REFUSED) from None
        finally:
            _logout(client)

    def _read(self, client: imaplib.IMAP4, password: SecretStr, since: date) -> MailboxFetch:
        _login(client, self._user, password)
        status, _ = client.select(quoted(self._folder), readonly=True)
        if status != OK:
            raise MailboxConfigRejected(_FOLDER_FAILED)
        uids = self._search(client, since)
        kept = uids[-MAX_MESSAGES:]
        if not kept:
            return MailboxFetch(beyond_cap=0)
        status, data = client.uid("FETCH", ",".join(kept), SIZE_ITEMS)
        if status != OK:
            raise MailboxConfigRejected(_FETCH_FAILED)
        sizes = _sizes(data)
        small = [uid for uid in kept if _fits(sizes.get(uid))]
        messages: list[bytes] = []
        bodiless = 0
        for uid in small:
            status, data = client.uid("FETCH", uid, FETCH_ITEMS)
            if status != OK:
                raise MailboxConfigRejected(_FETCH_FAILED)
            bodies = _messages(data)
            bodiless += 0 if bodies else 1
            messages.extend(bodies)
        return MailboxFetch(
            messages=tuple(messages),
            oversize=len(kept) - len(small),
            bodiless=bodiless,
            beyond_cap=len(uids) - len(kept),
        )

    def _search(self, client: imaplib.IMAP4, since: date) -> list[str]:
        """Every matching UID, each once, in ascending order."""
        found: set[int] = set()
        for sender in self._senders:
            status, data = client.uid("SEARCH", "FROM", quoted(sender), "SINCE", imap_date(since))
            if status != OK:
                raise MailboxConfigRejected(_SEARCH_FAILED)
            for line in data:
                if isinstance(line, bytes):
                    found.update(int(uid) for uid in _UID.findall(line))
        return [str(uid) for uid in sorted(found)]


def _login(client: imaplib.IMAP4, user: str, password: SecretStr) -> None:
    """Log in; a refusal is :class:`MailboxAuthFailed`, a broken connection is not."""
    try:
        client.login(user, password.get_secret_value())
    except imaplib.IMAP4.abort:
        raise MailboxUnavailable(_UNREACHABLE) from None
    except (imaplib.IMAP4.error, UnicodeEncodeError):  # a NO, or a value IMAP cannot carry
        raise MailboxAuthFailed(_AUTH_FAILED) from None


def _logout(client: imaplib.IMAP4) -> None:
    """Say goodbye; a failure here changes nothing already read."""
    try:
        client.logout()
    except Exception:  # the connection may already be gone
        with contextlib.suppress(Exception):  # nothing is left to close
            client.shutdown()


# mypy --strict checks here that the adapter satisfies the port.
_MAILBOX_PORT: Final[type[MailboxPort]] = ImapMailbox
