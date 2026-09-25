"""The Watcher's ports: the read-only mailbox, the digest parser and the run records (story 2.3).

:class:`MailboxPort` reads raw alert e-mails and nothing else: it never flags, marks, moves,
deletes or sends. A :data:`DigestParser` turns one raw e-mail into a
:class:`propulse.domain.watcher.ParsedDigest`, or ``None`` when it is not from an allowed
sender. :class:`WatcherRunRepository` is the append-only ``watcher_runs`` table.
"""

from collections.abc import Callable
from datetime import date
from typing import Protocol

from propulse.domain.watcher import MailboxFetch, ParsedDigest, WatcherRun

type DigestParser = Callable[[bytes], ParsedDigest | None]


class MailboxPort(Protocol):
    """The job-alert mailbox, read-only."""

    def is_configured(self) -> bool:
        """Whether an address and a password reached this process; nothing is connected."""
        ...

    def fetch(self, since: date) -> MailboxFetch:
        """The alert e-mails from an allowed sender received on or after ``since``.

        Args:
            since: The first day to read.

        Returns:
            The raw messages, oldest first, each once, within the size and count caps, with how
            many were skipped; their read state is unchanged.

        Raises:
            MailboxUnavailable: The mailbox could not be reached or read.
            MailboxAuthFailed: The mailbox refused the login.
            MailboxConfigRejected: The mailbox refused the folder, a search or a fetch.
        """
        ...


class WatcherRunRepository(Protocol):
    """The append-only record of every Watcher run."""

    def record(self, run: WatcherRun) -> None:
        """Append ``run``.

        Raises:
            StoreError: It could not be written.
        """
        ...

    def latest(self) -> WatcherRun | None:
        """The last run, or ``None``.

        Raises:
            StoreError: The store could not be read.
        """
        ...

    def last_success(self) -> WatcherRun | None:
        """The last ``ok`` run, or ``None``.

        Raises:
            StoreError: The store could not be read.
        """
        ...

    def last_fetched(self) -> WatcherRun | None:
        """The last run whose fetch completed (``ok`` or ``format_changed``), or ``None``.

        Raises:
            StoreError: The store could not be read.
        """
        ...
