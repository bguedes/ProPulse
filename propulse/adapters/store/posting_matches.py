"""The match decisions store: ``posting_match_decisions`` (story 8.4b).

:class:`StorePostingMatches` implements
:class:`propulse.ports.posting_matches.PostingMatchRepository` on the domain unit of work. Rows
are append-only (migration ``0025`` triggers); an Offer's decisions come back oldest first, by
id (UUIDv7, so in the order written). The Offer is never written here. Story 9.3 (migration
``0037``): a decision may carry a ``reason``, ``clear_match`` or ``overrides_clear_match``.
"""

from collections.abc import Callable, Collection, Mapping
from datetime import UTC, datetime
from types import MappingProxyType
from typing import Final
from uuid import UUID

from sqlalchemy import ForeignKey, Integer, Select, Text, select
from sqlalchemy.exc import OperationalError, SQLAlchemyError
from sqlalchemy.orm import Mapped, mapped_column

from propulse.adapters.store.audit_log import StoreBase
from propulse.adapters.store.postings import CHUNK
from propulse.adapters.store.sessions import StoreSessions
from propulse.domain.ids import uuid7
from propulse.domain.posting_match import (
    Decision,
    DecisionActor,
    MatchDecision,
    MatchReason,
    NewMatchDecision,
)
from propulse.observability import format_timestamp
from propulse.ports.errors import StoreError, StoreUnavailable
from propulse.ports.posting_matches import PostingMatchRepository

type Clock = Callable[[], datetime]

_READ_FAILED: Final = "the store failed to read the match decisions"
_WRITE_FAILED: Final = "the store failed to record the match decision"
_ROW_INVALID: Final = "a posting_match_decisions row could not be read back"
_ACTORS: Final[Mapping[str, DecisionActor]] = MappingProxyType(
    {"bruno": "bruno", "system": "system"}
)


class PostingMatchDecisionRow(StoreBase):
    """One ``posting_match_decisions`` row."""

    __tablename__ = "posting_match_decisions"

    id: Mapped[str] = mapped_column(Text, primary_key=True)
    offer_id: Mapped[str] = mapped_column(Text, ForeignKey("offers.id"))
    url: Mapped[str] = mapped_column(Text)
    rank: Mapped[int] = mapped_column(Integer)
    run_key: Mapped[str] = mapped_column(Text)
    decision: Mapped[str] = mapped_column(Text)
    actor: Mapped[str] = mapped_column(Text)
    decided_at: Mapped[str] = mapped_column(Text)
    reason: Mapped[str | None] = mapped_column(Text, nullable=True)


def _system_clock() -> datetime:
    return datetime.now(UTC)


def to_decision(row: PostingMatchDecisionRow) -> MatchDecision:
    """Rebuild the stored decision from ``row``.

    Raises:
        StoreError: The row does not hold a valid decision. The message names no content.
    """
    actor = _ACTORS.get(row.actor)
    if actor is None:
        raise StoreError(_ROW_INVALID)
    try:
        return MatchDecision(
            offer_id=UUID(row.offer_id),
            url=row.url,
            rank=row.rank,
            run_key=row.run_key,
            decision=Decision(row.decision),
            actor=actor,
            decided_at=row.decided_at,
            reason=None if row.reason is None else MatchReason(row.reason),
        )
    except ValueError as err:
        raise StoreError(_ROW_INVALID) from err


class StorePostingMatches:
    """Appends match decisions and reads them back."""

    def __init__(self, sessions: StoreSessions, *, clock: Clock = _system_clock) -> None:
        """Bind the repository to the store's sessions.

        Args:
            sessions: The :class:`StoreSessions` whose unit of work reads and writes.
            clock: Returns the current UTC time, for ``decided_at``.
        """
        self._sessions = sessions
        self._clock = clock

    def add(self, decision: NewMatchDecision) -> MatchDecision:
        """Append ``decision`` (see the port).

        Raises:
            StoreUnavailable: The database could not be written.
            StoreError: Any other failure; nothing was written.
        """
        row = PostingMatchDecisionRow(
            id=str(uuid7()),
            offer_id=str(decision.offer_id),
            url=decision.url,
            rank=decision.rank,
            run_key=decision.run_key,
            decision=decision.decision.value,
            actor=decision.actor,
            decided_at=format_timestamp(self._clock()),
            reason=None if decision.reason is None else decision.reason.value,
        )
        try:
            with self._sessions.unit_of_work(immediate=True) as uow:
                uow.session.add(row)
                uow.session.flush()
                stored = to_decision(row)
                uow.commit()
                return stored
        except StoreError:
            raise
        except OperationalError as err:
            raise StoreUnavailable(_WRITE_FAILED) from err
        except SQLAlchemyError as err:
            raise StoreError(_WRITE_FAILED) from err

    def for_offer(self, offer_id: UUID) -> tuple[MatchDecision, ...]:
        """The Offer's decisions, oldest first (see the port)."""
        return self.for_offers((offer_id,)).get(offer_id, ())

    def for_offers(self, offer_ids: Collection[UUID]) -> Mapping[UUID, tuple[MatchDecision, ...]]:
        """Each Offer's decisions, oldest first (see the port)."""
        ids = sorted(str(offer_id) for offer_id in offer_ids)
        found: dict[UUID, list[MatchDecision]] = {}
        try:
            with self._sessions.unit_of_work() as uow:
                for start in range(0, len(ids), CHUNK):
                    for row in uow.session.scalars(_of(ids[start : start + CHUNK])):
                        decision = to_decision(row)
                        found.setdefault(decision.offer_id, []).append(decision)
        except StoreError:
            raise
        except OperationalError as err:
            raise StoreUnavailable(_READ_FAILED) from err
        except SQLAlchemyError as err:
            raise StoreError(_READ_FAILED) from err
        return MappingProxyType({key: tuple(value) for key, value in found.items()})


def _of(offer_ids: list[str]) -> Select[tuple[PostingMatchDecisionRow]]:
    """The decisions of those Offers, in the order written."""
    return (
        select(PostingMatchDecisionRow)
        .where(PostingMatchDecisionRow.offer_id.in_(offer_ids))
        .order_by(PostingMatchDecisionRow.id)
    )


# mypy --strict checks here that the store satisfies the port.
_POSTING_MATCHES_PORT: Final[type[PostingMatchRepository]] = StorePostingMatches
