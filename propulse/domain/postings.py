"""A posting read from the employer's page: its text and its apply URL (ADR-0010, story 8.4a).

After a resolution finds candidates, the top candidate's posting is read with the reader for
its ATS kind. A :class:`PostingRead` is that read's outcome, with a named :class:`ReadStatus`:
``ok`` carries the description as plain text, capped at :data:`MAX_DESCRIPTION_LENGTH` like a
paste, and the apply URL (the posting's own when it is ``https://``, else the candidate's);
``unreachable`` carries the fetch status as its cause; ``unparseable`` a named cause; and
``empty_description`` says the page answered with no text. A :class:`StoredPostingRead` is one
append-only row: which Offer, which attempt (its run key) and which candidate (its rank).

A read never changes the Offer: it stays ``snippet_only`` until Bruno confirms the match
(story 8.4b), and "fetched" is derived, never stored. Nothing here fetches or parses HTML.
"""

import re
from dataclasses import dataclass, field
from datetime import UTC, date, datetime
from enum import StrEnum, unique
from typing import Final
from uuid import UUID

from propulse.domain.hashing import short_hash
from propulse.domain.ids import uuid7
from propulse.domain.run_keys import KEY_SEPARATOR

MAX_DESCRIPTION_LENGTH: Final = 100_000
"""The longest description kept, in characters: the cap a pasted posting has."""
TOP_RANK: Final = 1
"""The overnight run reads only the best candidate (8.4b reads the next one on a rejection)."""
HTTPS_PREFIX: Final = "https://"
READ_MARKER: Final = "read"

NO_POSTING_ID: Final = "no_posting_id"
"""The candidate's URL does not hold the identifier the kind's API needs."""
NO_JOB_POSTING: Final = "no_job_posting"
"""The page holds no JSON-LD ``JobPosting``, or none that is a well-formed object."""
POSTING_NOT_LISTED: Final = "posting_not_listed"
"""The board's list no longer has the candidate's posting (Ashby)."""
NOT_A_READER_KIND: Final = "not_a_reader_kind"
"""No reader exists for the employer's ATS kind."""


@unique
class ReadStatus(StrEnum):
    """How reading one candidate's posting ended."""

    OK = "ok"
    UNREACHABLE = "unreachable"
    """The read was refused or failed; the cause is its fetch status."""
    UNPARSEABLE = "unparseable"
    """The page or the API answered, and not in the expected shape; the cause names how."""
    EMPTY_DESCRIPTION = "empty_description"
    """The posting was found and holds no text."""


@dataclass(frozen=True)
class PostingRead:
    """One read of a candidate's posting.

    Attributes:
        url: The candidate's URL, the one read.
        status: How it ended.
        cause: The named reason for a status other than ``ok``; ``None`` otherwise.
        description: The plain-text description when ``ok``; ``None`` otherwise.
        apply_url: The apply URL when ``ok``; ``None`` otherwise.
        published: The day the posting was published, ``YYYY-MM-DD``, when the source says
            it (story 9.3); ``None`` otherwise.
    """

    url: str
    status: ReadStatus
    cause: str | None = None
    description: str | None = None
    apply_url: str | None = None
    published: str | None = None

    @property
    def description_length(self) -> int:
        """The description's length in characters; 0 without one."""
        return len(self.description or "")


@dataclass(frozen=True)
class StoredPostingRead:
    """A stored read.

    Attributes:
        offer_id: The Offer whose candidate was read.
        run_key: The resolution attempt's run key.
        rank: The candidate's rank in that attempt.
        read: The read itself.
        read_at: When it was stored; UTC ISO-8601 with a trailing ``Z``.
        id: Its UUIDv7: what Bruno confirms or rejects (story 8.4b).
    """

    offer_id: UUID
    run_key: str
    rank: int
    read: PostingRead
    read_at: str
    id: UUID = field(default_factory=uuid7)


def _is_https_url(value: str | None) -> bool:
    """Whether ``value`` is one printable ``https://`` URL without a space."""
    return (
        value is not None
        and value.startswith(HTTPS_PREFIX)
        and len(value) > len(HTTPS_PREFIX)
        and value.isprintable()
        and " " not in value
    )


_ISO_DAY: Final = re.compile(r"^(\d{4})-(\d{2})-(\d{2})")
MS_PER_SECOND: Final = 1000


def publication_day(value: object) -> str | None:
    """The day ``value`` names, ``YYYY-MM-DD``, or ``None`` when it names none.

    An ISO-8601 date or date-time string (its day as written), or a Unix time in milliseconds
    (Lever's ``createdAt``), read in UTC.
    """
    if isinstance(value, bool):
        return None
    if isinstance(value, int) and value > 0:
        try:
            return datetime.fromtimestamp(value / MS_PER_SECOND, UTC).date().isoformat()
        except (OverflowError, OSError, ValueError):
            return None
    if not isinstance(value, str):
        return None
    found = _ISO_DAY.match(value.strip())
    if found is None:
        return None
    try:
        return date(int(found[1]), int(found[2]), int(found[3])).isoformat()
    except ValueError:
        return None


def read_ok(url: str, text: str, apply_url: str | None, published: object = None) -> PostingRead:
    """The read of ``url`` that yielded ``text``.

    Args:
        url: The candidate's URL.
        text: The description as plain text; it is stripped and capped at
            :data:`MAX_DESCRIPTION_LENGTH` characters.
        apply_url: The posting's apply URL, if it gave one; kept only when ``https://``.
        published: The source's publication date, as it gave it (:func:`publication_day`).

    Returns:
        ``ok`` with the description and the apply URL (``url`` when the posting's is not
        kept); ``empty_description`` when ``text`` is blank.
    """
    description = text.strip()[:MAX_DESCRIPTION_LENGTH].rstrip()
    if not description:
        return PostingRead(url, ReadStatus.EMPTY_DESCRIPTION)
    kept = apply_url if apply_url is not None and _is_https_url(apply_url) else url
    return PostingRead(
        url,
        ReadStatus.OK,
        description=description,
        apply_url=kept,
        published=publication_day(published),
    )


def read_unreachable(url: str, fetch_status: str) -> PostingRead:
    """The read of ``url`` that the fetcher answered with ``fetch_status``."""
    return PostingRead(url, ReadStatus.UNREACHABLE, cause=fetch_status)


def read_unparseable(url: str, cause: str) -> PostingRead:
    """The read of ``url`` whose answer was not the expected shape, by ``cause``."""
    return PostingRead(url, ReadStatus.UNPARSEABLE, cause=cause)


def posting_read_run_key(attempt_run_key: str) -> str:
    """The careers run key of a read that follows an attempt in a run of its own.

    ``short_hash(attempt_run_key | read)``: 16 hex characters, as the fetcher requires.
    """
    return short_hash(KEY_SEPARATOR.join((attempt_run_key, READ_MARKER)))
