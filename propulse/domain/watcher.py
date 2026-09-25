"""The Watcher's records: what one mailbox run found, and the Source state they add up to (2.3).

A :class:`MailboxFetch` is what one read of the mailbox returned; a :class:`ParsedDigest` is
one e-mail read into :class:`RawOffer` cards, or recognised as not a digest, or refused as
unauthenticated. A :class:`WatcherRun` is one run's append-only record; the Source state and
the last successful pull are derived from these records only (:func:`watcher_state`).
:func:`since_date` is the first day a run asks the mailbox for: the day before the last run
whose fetch completed (``ok`` or ``format_changed``), or ``first_run_days`` back on the first
one, never more than :data:`MAX_LOOKBACK_DAYS` back. A manual run may name its own first day
(:func:`check_since`): within :data:`MAX_LOOKBACK_DAYS` of today in the Watcher's time zone and
not after it; the run then reads from the earlier of that day and the computed one.

A digest whose format changed is named in its run by its ``Date`` header only
(:class:`DigestProblem`): enough to find it in the mailbox, with no subject, title or URL.

Nothing here holds a mailbox address, a password, a subject or a body; a digest is known by its
hash, and by its ``Date`` header when its format changed.
"""

from datetime import UTC, date, datetime, timedelta
from email.utils import parsedate_to_datetime
from typing import Annotated, Final, Literal
from uuid import UUID

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field

from propulse.domain.offers import RawOffer

type WatcherTrigger = Literal["schedule", "manual"]
type WatcherStatus = Literal[
    "ok",
    "unconfigured",
    "degraded_unreachable",
    "degraded_auth",
    "degraded_config",
    "format_changed",
    "failed",
]
type SourceState = Literal["never_run", "ok", "unconfigured", "degraded", "format_changed"]
type DigestKind = Literal["digest", "not_digest", "unauthenticated"]

TRIGGERS: Final = ("schedule", "manual")
STATUSES: Final = (
    "ok",
    "unconfigured",
    "degraded_unreachable",
    "degraded_auth",
    "degraded_config",
    "format_changed",
    "failed",
)
FETCH_COMPLETED: Final = frozenset({"ok", "format_changed"})
"""The statuses of a run whose mailbox read completed: they advance the next run's window."""
MAX_LOOKBACK_DAYS: Final = 30
FORMAT_CHANGED_ZERO: Final = "digest format changed, zero Offers parsed"
SINCE_OUT_OF_RANGE: Final = (
    f"since must be a day within the last {MAX_LOOKBACK_DAYS} days and not in the future "
    "(YYYY-MM-DD)"
)
UNKNOWN_DATE: Final = "unknown date"
DIGEST_DATE_FORMAT: Final = "%Y-%m-%dT%H:%M:%SZ"
KEY_SET_COMMAND: Final = "uv run python -m companion key set imap"
CONFIG_FILE: Final = "propulse/config/watcher.toml"
REMEDIES: Final[dict[str, str]] = {
    "unconfigured": (
        "no mailbox credentials: store your Gmail address and app password with "
        f"`{KEY_SET_COMMAND}`, then restart ProPulse"
    ),
    "degraded_auth": (
        "the mailbox refused the login: store a new Google app password with "
        f"`{KEY_SET_COMMAND}`, then restart ProPulse"
    ),
    "degraded_unreachable": (
        "the mailbox could not be reached: check the network; the next run tries again"
    ),
    "degraded_config": (
        f"the mailbox refused the folder or a search: check `folder` in {CONFIG_FILE}, then "
        "restart ProPulse"
    ),
    "format_changed": (
        "a LinkedIn digest no longer reads as expected: the parser needs updating; the Offers "
        "it could read were kept"
    ),
    "failed": (
        "the run stopped inside ProPulse (the store, or a shutdown): check the app's output; "
        "the next run tries again"
    ),
}
"""What to do about each status that is not ``ok``; no status's remedy names a secret."""

Count = Annotated[int, Field(ge=0)]


class MailboxFetch(BaseModel):
    """What one read of the mailbox returned.

    Attributes:
        messages: The raw messages read, oldest first.
        oversize: How many matching messages were skipped for their size.
        beyond_cap: How many older matching messages were left for a later run by the cap.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    messages: tuple[bytes, ...] = ()
    oversize: Count = 0
    beyond_cap: Count = 0


class ParsedDigest(BaseModel):
    """One e-mail from an allowed sender, read.

    Attributes:
        digest_hash: The short hash of the raw message; the only trace of its content.
        kind: ``digest``; ``not_digest`` when it holds no job link at all (a notice); or
            ``unauthenticated`` when Gmail's own check does not vouch for LinkedIn.
        cards: The job cards read into Offers, in digest order.
        unparsed: How many anchored cards could not be read.
        sent_at: The message's ``Date`` header in UTC; ``None`` when absent or unreadable.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    digest_hash: str
    kind: DigestKind = "digest"
    cards: tuple[RawOffer, ...]
    unparsed: Count = 0
    sent_at: AwareDatetime | None = None

    @property
    def format_changed(self) -> bool:
        """A digest with no card at all, or with any card that could not be read."""
        return self.kind == "digest" and (not self.cards or self.unparsed > 0)

    @property
    def problem(self) -> str | None:
        """``digest format changed, zero Offers parsed``, ``..., N cards unparsed``, or ``None``."""
        if not self.format_changed:
            return None
        if not self.cards:
            return FORMAT_CHANGED_ZERO
        noun = "card" if self.unparsed == 1 else "cards"
        return f"digest format changed, {self.unparsed} {noun} unparsed"


class DigestProblem(BaseModel):
    """A digest whose format changed, as a run names it: its ``Date`` header and its counts.

    Attributes:
        sent_at: The digest's ``Date`` header in UTC; ``None`` when it could not be read.
        cards: How many of its cards were read.
        unparsed: How many of its anchored cards could not be read.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    sent_at: AwareDatetime | None
    cards: Count = 0
    unparsed: Count = 0

    @property
    def date_label(self) -> str:
        """``2026-09-24T13:38:27Z``, or ``unknown date``."""
        if self.sent_at is None:
            return UNKNOWN_DATE
        return self.sent_at.astimezone(UTC).strftime(DIGEST_DATE_FORMAT)

    @property
    def label(self) -> str:
        """``format_changed digest 2026-09-24T13:38:27Z: 4 cards, 2 unparsed``."""
        return (
            f"format_changed digest {self.date_label}: {self.cards} cards, {self.unparsed} unparsed"
        )


class WatcherRun(BaseModel):
    """One Watcher run, as recorded in ``watcher_runs``.

    Attributes:
        id: Its UUIDv7.
        started_at: When it started; timezone-aware.
        finished_at: When it finished; timezone-aware.
        trigger: ``schedule`` or ``manual``.
        status: One of :data:`STATUSES`.
        messages: How many alert e-mails were read as digests.
        cards: How many job cards were read into Offers.
        created: How many of them were new Offers.
        duplicates: How many were already stored.
        unparsed: How many anchored cards, or unreadable digests, could not be read.
        ignored: How many messages were left aside: notices, unauthenticated or oversize mail.
        error_kind: The failure's type name, or ``format_changed``; ``None`` when ``ok``.
        offending_digests: The digests whose format changed, by ``Date`` header; they are
            reported by the run itself and its event, not stored in ``watcher_runs``.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    id: UUID
    started_at: datetime
    finished_at: datetime
    trigger: WatcherTrigger
    status: WatcherStatus
    messages: Count = 0
    cards: Count = 0
    created: Count = 0
    duplicates: Count = 0
    unparsed: Count = 0
    ignored: Count = 0
    error_kind: str | None = None
    offending_digests: tuple[DigestProblem, ...] = ()

    @property
    def remedy(self) -> str | None:
        """What to do about this run; ``None`` when it is ``ok``."""
        return REMEDIES.get(self.status)


class WatcherState(BaseModel):
    """The Source as the Watcher's records show it, and its schedule.

    Attributes:
        source_state: ``never_run``, ``ok``, ``unconfigured``, ``degraded`` or
            ``format_changed``, from the last run.
        last_run: The last run, or ``None``.
        last_successful_pull: When the last ``ok`` run finished, or ``None``.
        remedy: What to do about the last run, when it was not ``ok``.
        schedule_running: Whether the schedule is running.
        next_run: When the schedule fires next, while it runs.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    source_state: SourceState
    last_run: WatcherRun | None
    last_successful_pull: datetime | None
    remedy: str | None
    schedule_running: bool = False
    next_run: datetime | None = None


def source_state(status: WatcherStatus | None) -> SourceState:
    """The Source state a last run's status gives; ``never_run`` without a run."""
    if status is None:
        return "never_run"
    if status.startswith("degraded") or status == "failed":
        return "degraded"
    if status == "ok":
        return "ok"
    return "unconfigured" if status == "unconfigured" else "format_changed"


def watcher_state(
    latest: WatcherRun | None,
    last_success: WatcherRun | None,
    *,
    schedule_running: bool = False,
    next_run: datetime | None = None,
) -> WatcherState:
    """Derive the Source state from the last run and the last ``ok`` run."""
    return WatcherState(
        source_state=source_state(None if latest is None else latest.status),
        last_run=latest,
        last_successful_pull=None if last_success is None else last_success.finished_at,
        remedy=None if latest is None else latest.remedy,
        schedule_running=schedule_running,
        next_run=next_run if schedule_running else None,
    )


def since_date(last_fetched: WatcherRun | None, today: date, first_run_days: int) -> date:
    """The first day to ask the mailbox for.

    Args:
        last_fetched: The last run whose fetch completed (``ok`` or ``format_changed``).
        today: Today's UTC date.
        first_run_days: How far back the first run reads.

    Returns:
        The UTC day before that run started; ``first_run_days`` before ``today`` when there
        was none; never earlier than :data:`MAX_LOOKBACK_DAYS` before ``today``.
    """
    earliest = today - timedelta(days=MAX_LOOKBACK_DAYS)
    if last_fetched is None:
        return max(today - timedelta(days=first_run_days), earliest)
    return max(last_fetched.started_at.astimezone(UTC).date() - timedelta(days=1), earliest)


def date_header_utc(value: str | None) -> datetime | None:
    """A ``Date`` header as an aware UTC datetime (a zone-less one read as UTC).

    Returns:
        ``None`` when the header is absent, unreadable or out of range.
    """
    if value is None:
        return None
    try:
        moment = parsedate_to_datetime(value)
        if moment.tzinfo is None:
            return moment.replace(tzinfo=UTC)
        return moment.astimezone(UTC)
    except (TypeError, ValueError, IndexError, OverflowError):
        return None


def check_since(since: date, today: date) -> date:
    """A manual run's own first day, checked.

    Args:
        since: The first day asked for.
        today: Today's date in the Watcher's configured time zone.

    Returns:
        ``since``.

    Raises:
        ValueError: ``since`` is in the future or more than :data:`MAX_LOOKBACK_DAYS` back.
    """
    if since > today or since < today - timedelta(days=MAX_LOOKBACK_DAYS):
        raise ValueError(SINCE_OUT_OF_RANGE)
    return since
