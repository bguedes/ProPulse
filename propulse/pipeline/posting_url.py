"""A pasted apply URL, read for Bruno through the employer readers (ADR-0010, story 8.4c).

:class:`PostingUrlReader` reads the posting behind an apply URL Bruno pasted without its text.
:func:`~propulse.domain.careers_urls.readable_target` decides whether ProPulse may read it and
with which registry entry; a URL it refuses raises
:class:`~propulse.ports.errors.ApplyUrlNotReadable` before any request; one whose host is
undeclared but could be declared (``https``, port 443, a public DNS name, no job board) raises
its subclass :class:`~propulse.ports.errors.ApplyUrlUndeclared`, and nothing is sent to that host
either: ProPulse proposes an entry instead (story 8.6b). A readable one is read
with the 8.4a reader of that entry's kind, inside one careers fetcher run opened for this
request (GET only, ``robots.txt``, spacing, the cap and the run's audit entry, story 8.2),
keyed by :func:`~propulse.domain.careers_urls.url_read_run_key` from the Offer, the URL and a
fresh UUIDv7. A read that is not ``ok`` raises :class:`~propulse.ports.errors.PostingUnreadable`.

Nothing is stored here: the caller hydrates the Offer with the read's text. No posting read
row is written, since its rank and run key belong to resolution. ``offer.posting_url_read``
carries the read's status, host, cause and description length and hash, never its text; a
run or reader that raises is emitted with status ``raised`` and the error's type, and answers
:class:`~propulse.ports.errors.PostingUnreadable`.
"""

from collections.abc import Callable
from typing import Final
from uuid import UUID

from propulse import observability
from propulse.domain.careers_urls import (
    URL_RANK,
    URL_SIMILARITY,
    ascii_url,
    readable_target,
    url_host,
    url_read_run_key,
)
from propulse.domain.components import Component
from propulse.domain.employers import Employer, RegistryLike, registry_now
from propulse.domain.hashing import short_hash
from propulse.domain.hosts import host_of
from propulse.domain.ids import uuid7
from propulse.domain.job_boards import job_board_of
from propulse.domain.postings import PostingRead, ReadStatus
from propulse.domain.resolution import Candidate
from propulse.domain.url_targets import UrlTarget, classify_url
from propulse.ports.careers import CareersFetcher, CareersRun
from propulse.ports.errors import ApplyUrlNotReadable, ApplyUrlUndeclared, PostingUnreadable

URL_READ_EVENT: Final = "offer.posting_url_read"
MAX_PAYLOAD_TEXT: Final = 200
UNKNOWN_HOST: Final = "unknown"
RAISED: Final = "raised"
"""The status of a read whose run or reader raised; the payload names the error's type only."""

type PostingReader = Callable[[CareersRun, Employer, Candidate], PostingRead]
type RunHook = Callable[[CareersRun], None]
"""Called inside the read's run before the read: records what the host's first contact found."""


def _host(url: str) -> str:
    """The host a message names: the URL's, else ``unknown``; capped."""
    return (url_host(url) or host_of(url.strip()) or UNKNOWN_HOST)[:MAX_PAYLOAD_TEXT]


class PostingUrlReader:
    """Reads the posting behind a pasted apply URL, when ProPulse may read its host."""

    def __init__(
        self,
        registry: RegistryLike,
        fetcher: CareersFetcher,
        read: PostingReader,
        *,
        new_nonce: Callable[[], UUID] = uuid7,
    ) -> None:
        """Wire the reader.

        Args:
            registry: The employer registry, or what reads it now (story 8.6a): its hosts, and
                its board entries.
            fetcher: Opens the careers run the read goes through.
            read: The 8.4a reader: one candidate, through a run, with its entry's reader.
            new_nonce: A fresh UUIDv7 for each request's run key.
        """
        self._registry = registry
        self._fetcher = fetcher
        self._read = read
        self._new_nonce = new_nonce

    def read(self, offer_id: UUID, url: str, *, before: RunHook | None = None) -> PostingRead:
        """Read the posting at ``url`` for the Offer ``offer_id``.

        Args:
            offer_id: The Offer the URL was pasted for.
            url: The apply URL as Bruno pasted it, already checked as a URL.
            before: Called inside the run before the read (story 8.6b).

        Returns:
            The ``ok`` read, with its text.

        Raises:
            ApplyUrlUndeclared: ``url``'s host is undeclared and could be declared; nothing
                was requested.
            ApplyUrlNotReadable: ProPulse may not read ``url``; nothing was requested.
            PostingUnreadable: The read did not come back ``ok``, or its run or reader raised
                (emitted with status ``raised`` and the error's type).
        """
        host = _host(url)
        target = readable_target(url, registry_now(self._registry))
        if target is None:
            found = classify_url(url)
            if isinstance(found, UrlTarget) and not found.is_board:
                raise ApplyUrlUndeclared(found.host)
            raise ApplyUrlNotReadable(host)
        employer, candidate = target
        return self._read_target(offer_id, employer, candidate, host, before)

    def read_entry(
        self, offer_id: UUID, employer: Employer, url: str, *, before: RunHook | None = None
    ) -> PostingRead:
        """Read the posting at ``url`` with ``employer``'s reader: a declared entry's posting.

        For a proposal Bruno has just accepted from an offer's Brief (story 8.6a): the entry
        is declared, the posting is the one he saw; or for an entry he has just declared from
        a pasted URL (story 8.6b), ``before`` recording its host's ``robots.txt`` sitemaps in
        the same run. The URL must still be ``https`` on port 443 and on no job board.

        Raises:
            ApplyUrlNotReadable: The URL is not ``https``, or on a job board; nothing was sent.
            PostingUnreadable: As :meth:`read`.
        """
        host = _host(url)
        checked = url_host(url)
        if checked is None or job_board_of(checked) is not None:
            raise ApplyUrlNotReadable(host)
        candidate = Candidate(
            rank=URL_RANK,
            title="",
            location=None,
            url=ascii_url(url) or url.strip(),
            similarity=URL_SIMILARITY,
        )
        return self._read_target(offer_id, employer, candidate, host, before)

    def observe(self, offer_id: UUID, url: str, before: RunHook) -> None:
        """Open a run for ``url``'s host and call ``before`` in it, reading no posting.

        For an entry declared from a pasted URL whose Offer was hydrated meanwhile (story
        8.6b): the host's first contact is still recorded, and the Offer's text is left alone.
        A run that raises is emitted and swallowed.
        """
        run_key = url_read_run_key(offer_id, ascii_url(url) or url.strip(), self._new_nonce())
        try:
            with self._fetcher.run(run_key) as run:
                before(run)
        except Exception as err:  # nothing to answer: the declaration stands
            observability.emit(
                URL_READ_EVENT,
                component=Component.CAREERS,
                level="error",
                actor="bruno",
                offer_id=offer_id,
                run_key=run_key,
                status=RAISED,
                payload={"host": _host(url), **observability.describe_error(err)},
            )

    def _read_target(  # noqa: PLR0913 - one read's whole context
        self,
        offer_id: UUID,
        employer: Employer,
        candidate: Candidate,
        host: str,
        before: RunHook | None = None,
    ) -> PostingRead:
        """Read ``candidate`` in a run of its own, emit the read, and answer it when ``ok``."""
        run_key = url_read_run_key(offer_id, candidate.url, self._new_nonce())
        try:
            with self._fetcher.run(run_key) as run:
                if before is not None:
                    before(run)
                read = self._read(run, employer, candidate)
        except Exception as err:  # the request answers a refusal, never a bare 500
            observability.emit(
                URL_READ_EVENT,
                component=Component.CAREERS,
                level="error",
                actor="bruno",
                offer_id=offer_id,
                run_key=run_key,
                status=RAISED,
                payload={
                    "employer": employer.name[:MAX_PAYLOAD_TEXT],
                    "host": host,
                    **observability.describe_error(err),
                },
            )
            raise PostingUnreadable(host) from err
        observability.emit(
            URL_READ_EVENT,
            component=Component.CAREERS,
            actor="bruno",
            offer_id=offer_id,
            run_key=run_key,
            status=read.status.value,
            payload={
                "employer": employer.name[:MAX_PAYLOAD_TEXT],
                "host": host,
                "description_length": read.description_length,
                **({"description_hash": short_hash(read.description)} if read.description else {}),
                **({"cause": read.cause[:MAX_PAYLOAD_TEXT]} if read.cause else {}),
            },
        )
        if read.status is not ReadStatus.OK or not read.description:
            raise PostingUnreadable(host)
        return read
