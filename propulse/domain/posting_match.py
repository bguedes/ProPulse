"""The match, confirmed in one click: the current proposal and Bruno's decisions (story 8.4b).

An Offer is ``fetched`` while its stored hydration is ``snippet_only`` and it has a current
proposal. ``fetched`` is derived on every read, never stored: confirming stores ``driven``.

The current proposal (:func:`current_proposal`) is the lowest-rank candidate of the Offer's
latest resolution attempt that has no decision for this Offer, and only when that candidate
has an ``ok`` posting read. A candidate has a decision when one is stored for its attempt and
rank, or when its URL was ever ``rejected`` or ``unreadable`` for this Offer, whatever the
attempt: such a URL is never proposed again.

A :class:`MatchDecision` is one append-only row. Nothing here reads a store or fetches.

Story 9.3: a clear match is confirmed automatically, actor ``system``, reason
``clear_match`` (:func:`auto_confirmation`); Bruno's later rejection of it carries the reason
``overrides_clear_match``, so the thresholds can be measured. Once any rejection is stored for an
Offer, nothing is ever confirmed automatically for it again (:func:`ever_rejected`).
"""

from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from enum import StrEnum, unique
from types import MappingProxyType
from typing import Final, Literal
from uuid import UUID

from propulse.domain.applications import ApplicationStatus
from propulse.domain.hashing import short_hash
from propulse.domain.hosts import host_of
from propulse.domain.offers import Offer, PostingMatch
from propulse.domain.postings import ReadStatus, StoredPostingRead
from propulse.domain.resolution import Candidate, ResolutionAttempt
from propulse.domain.run_keys import KEY_SEPARATOR

SNIPPET_ONLY: Final = "snippet_only"
REJECT_MARKER: Final = "reject"
UNKNOWN_HOST: Final = "-"

type DecisionActor = Literal["system", "bruno"]


@unique
class Decision(StrEnum):
    """What was decided about one candidate for one Offer."""

    CONFIRMED = "confirmed"
    REJECTED = "rejected"
    """Bruno said it is not this posting."""
    UNREADABLE = "unreadable"
    """A rejection walked to it and its posting read ``unparseable`` or ``empty_description``.

    An ``unreachable`` read records no decision: it is transient, and the overnight sweep reads
    the first undecided candidate again after ``RETRY_AFTER``."""


@unique
class MatchReason(StrEnum):
    """Why a decision was taken, when it is not Bruno's plain answer (story 9.3)."""

    CLEAR_MATCH = "clear_match"
    """A clear match was confirmed automatically (:mod:`propulse.domain.clear_match`)."""
    OVERRIDES_CLEAR_MATCH = "overrides_clear_match"
    """Bruno rejected a match confirmed automatically."""


REASON_OF: Final[Mapping[MatchReason, tuple[Decision, DecisionActor]]] = MappingProxyType(
    {
        MatchReason.CLEAR_MATCH: (Decision.CONFIRMED, "system"),
        MatchReason.OVERRIDES_CLEAR_MATCH: (Decision.REJECTED, "bruno"),
    }
)
"""The one decision and actor each reason may go with."""


NEVER_AGAIN: Final = frozenset({Decision.REJECTED, Decision.UNREADABLE})
"""The decisions whose URL is never proposed again for the Offer, across attempts."""


@dataclass(frozen=True)
class NewMatchDecision:
    """One decision, before it is stored.

    Attributes:
        offer_id: The Offer.
        url: The candidate's URL.
        rank: The candidate's rank in its attempt.
        run_key: The attempt's run key.
        decision: What was decided.
        actor: ``bruno`` for his confirmation or rejection, ``system`` for an unreadable one
            or a clear match.
        reason: Why, for a clear match and its rejection; ``None`` otherwise.
    """

    offer_id: UUID
    url: str
    rank: int
    run_key: str
    decision: Decision
    actor: DecisionActor
    reason: MatchReason | None = field(default=None, kw_only=True)

    def __post_init__(self) -> None:
        """A reason goes with its one decision and actor (the ``0037`` CHECK, mirrored).

        Raises:
            ValueError: ``clear_match`` on anything but a ``system`` confirmation, or
                ``overrides_clear_match`` on anything but Bruno's rejection.
        """
        if self.reason is None:
            return
        allowed = REASON_OF[self.reason]
        if allowed != (self.decision, self.actor):
            raise ValueError(f"{self.reason.value} goes with {allowed[0].value} by {allowed[1]}")


@dataclass(frozen=True)
class Reverted:
    """A posting confirmed automatically, taken back (story 9.3).

    Attributes:
        offer: The Offer as now stored: ``snippet_only``, without text nor apply URL.
        application_status: Its Application's status after, ``None`` without one.
    """

    offer: Offer
    application_status: ApplicationStatus | None


@dataclass(frozen=True)
class MatchDecision(NewMatchDecision):
    """A stored decision.

    Attributes:
        decided_at: When it was stored; UTC ISO-8601 with a trailing ``Z``.
    """

    decided_at: str


def decision_for(
    offer_id: UUID,
    attempt: ResolutionAttempt,
    candidate: Candidate,
    decision: Decision,
    actor: DecisionActor,
    reason: MatchReason | None = None,
) -> NewMatchDecision:
    """The decision ``decision`` about ``candidate`` of ``attempt``."""
    return NewMatchDecision(
        offer_id=offer_id,
        url=candidate.url,
        rank=candidate.rank,
        run_key=attempt.run_key,
        decision=decision,
        actor=actor,
        reason=reason,
    )


def auto_confirmation(decisions: Iterable[NewMatchDecision]) -> NewMatchDecision | None:
    """The Offer's latest decision when it is a clear match confirmed automatically.

    ``decisions`` come oldest first; a later decision of any kind supersedes the confirmation.
    """
    made = tuple(decisions)
    if not made:
        return None
    latest = made[-1]
    automatic = (
        latest.decision is Decision.CONFIRMED
        and latest.actor == "system"
        and latest.reason is MatchReason.CLEAR_MATCH
    )
    return latest if automatic else None


def ever_rejected(decisions: Iterable[NewMatchDecision]) -> bool:
    """Whether Bruno ever rejected a posting for the Offer: then nothing confirms itself."""
    return any(d.decision is Decision.REJECTED for d in decisions)


def is_decided(run_key: str, candidate: Candidate, decisions: Iterable[NewMatchDecision]) -> bool:
    """Whether ``candidate`` of the attempt ``run_key`` has a decision (see the module)."""
    return any(
        (d.run_key == run_key and d.rank == candidate.rank)
        or (d.url == candidate.url and d.decision in NEVER_AGAIN)
        for d in decisions
    )


def first_undecided(
    run_key: str, candidates: Iterable[Candidate], decisions: Iterable[NewMatchDecision]
) -> Candidate | None:
    """The lowest-rank of the attempt ``run_key``'s ``candidates`` without a decision, or ``None``.

    The candidate a rejection walks to next, and the one the overnight run reads.
    """
    made = tuple(decisions)
    return next(
        (c for c in sorted(candidates, key=lambda c: c.rank) if not is_decided(run_key, c, made)),
        None,
    )


def next_undecided(
    attempt: ResolutionAttempt | None, decisions: Iterable[NewMatchDecision]
) -> Candidate | None:
    """The lowest-rank candidate of ``attempt`` without a decision, or ``None``."""
    if attempt is None:
        return None
    return first_undecided(attempt.run_key, attempt.candidates, decisions)


@dataclass(frozen=True)
class Proposal:
    """The current proposal: the candidate, its attempt and its ``ok`` read."""

    attempt: ResolutionAttempt
    candidate: Candidate
    read: StoredPostingRead

    @property
    def host(self) -> str:
        """The candidate's host; ``-`` when its URL has none."""
        return host_of(self.candidate.url) or UNKNOWN_HOST

    def view(self) -> PostingMatch:
        """What the API shows of it."""
        return PostingMatch(
            read_id=self.read.id,
            host=self.host,
            title=self.candidate.title,
            location=self.candidate.location,
            rank=self.candidate.rank,
        )


def current_proposal(
    offer: Offer,
    attempt: ResolutionAttempt | None,
    decisions: Iterable[NewMatchDecision],
    reads: Mapping[int, StoredPostingRead],
) -> Proposal | None:
    """The Offer's current proposal, or ``None``.

    Args:
        offer: The Offer; only a ``snippet_only`` one has a proposal.
        attempt: Its latest resolution attempt, or ``None`` before the first.
        decisions: Every decision stored for this Offer.
        reads: The latest ``ok`` read of each candidate of ``attempt``, by rank; a read of
            another attempt or another Offer, or one not ``ok``, is ignored.
    """
    if offer.hydration != SNIPPET_ONLY:
        return None
    candidate = next_undecided(attempt, decisions)
    if attempt is None or candidate is None:
        return None
    read = reads.get(candidate.rank)
    if (
        read is None
        or read.read.status is not ReadStatus.OK
        or read.offer_id != offer.id
        or read.run_key != attempt.run_key
        or read.rank != candidate.rank
    ):
        return None
    return Proposal(attempt, candidate, read)


def reject_run_key(attempt_run_key: str, read_id: UUID) -> str:
    """The careers run key of the reads a rejection of ``read_id`` walks to.

    ``short_hash(attempt_run_key | reject | read_id)``: 16 hex characters, as the fetcher
    requires.
    """
    return short_hash(KEY_SEPARATOR.join((attempt_run_key, REJECT_MARKER, str(read_id))))
