"""The resolution attempts store: ``resolution_attempts``, ``resolution_candidates`` (8.3b).

:class:`StoreResolutions` implements :class:`propulse.ports.resolution.ResolutionRepository` on
the domain unit of work. Rows are append-only (migration ``0023`` triggers). An attempt and its
candidates are written in one ``BEGIN IMMEDIATE`` unit of work; a run key already stored is
refused by the unique index and nothing is written. An Offer's latest attempt is its highest
id (UUIDv7, so the last written). :meth:`StoreResolutions.due` reads, for the resolution
worker's sweep, the Offers whose latest Score reaches a threshold and that have no attempt or
an ``employer_unreachable`` one old enough to retry, or whose latest attempt found candidates
and whose top candidate has no ``ok`` read yet: never read, or last read ``unreachable`` long
enough ago to retry (story 8.4a).
"""

from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass
from datetime import UTC, datetime
from types import MappingProxyType
from typing import Final
from uuid import UUID

from sqlalchemy import ForeignKey, Integer, Row, Text, select
from sqlalchemy.exc import OperationalError, SQLAlchemyError
from sqlalchemy.orm import Mapped, mapped_column

from propulse.adapters.store.audit_log import StoreBase
from propulse.adapters.store.offers import OfferRow
from propulse.adapters.store.postings import PostingReadRow
from propulse.adapters.store.scores import OfferScoreRow
from propulse.adapters.store.sessions import StoreSessions
from propulse.domain.ids import uuid7
from propulse.domain.postings import TOP_RANK, ReadStatus
from propulse.domain.resolution import (
    Candidate,
    NewResolutionAttempt,
    ResolutionAttempt,
    ResolutionStatus,
)
from propulse.observability import format_timestamp
from propulse.ports.errors import StoreError, StoreUnavailable
from propulse.ports.resolution import ResolutionRepository

type Clock = Callable[[], datetime]

_READ_FAILED: Final = "the store failed to read the resolution attempts"
_WRITE_FAILED: Final = "the store failed to record the resolution attempt"
_ROW_INVALID: Final = "a resolution_attempts row could not be read back"


class ResolutionAttemptRow(StoreBase):
    """One ``resolution_attempts`` row."""

    __tablename__ = "resolution_attempts"

    id: Mapped[str] = mapped_column(Text, primary_key=True)
    offer_id: Mapped[str] = mapped_column(Text, ForeignKey("offers.id"))
    run_key: Mapped[str] = mapped_column(Text, unique=True)
    input_hash: Mapped[str] = mapped_column(Text)
    employer: Mapped[str] = mapped_column(Text)
    status: Mapped[str] = mapped_column(Text)
    cause: Mapped[str | None] = mapped_column(Text, nullable=True)
    postings_seen: Mapped[int] = mapped_column(Integer)
    created_at: Mapped[str] = mapped_column(Text)


class ResolutionCandidateRow(StoreBase):
    """One ``resolution_candidates`` row."""

    __tablename__ = "resolution_candidates"

    id: Mapped[str] = mapped_column(Text, primary_key=True)
    attempt_id: Mapped[str] = mapped_column(Text, ForeignKey("resolution_attempts.id"))
    rank: Mapped[int] = mapped_column(Integer)
    title: Mapped[str] = mapped_column(Text)
    location: Mapped[str | None] = mapped_column(Text, nullable=True)
    url: Mapped[str] = mapped_column(Text)
    similarity: Mapped[int] = mapped_column(Integer)


@dataclass(frozen=True)
class _Latest:
    """An Offer's latest attempt, as the sweep needs it."""

    run_key: str
    status: str
    at: str


@dataclass(frozen=True)
class _TopReads:
    """The top candidates' reads, by ``(offer_id, run_key)``: the last one and whether any is ok."""

    last: Mapping[tuple[str, str], tuple[str, str]]
    read_ok: frozenset[tuple[str, str]]

    @classmethod
    def of(cls, rows: Iterable[Row[tuple[str, str, str, str]]]) -> "_TopReads":
        """From the reads' ``(offer_id, run_key, status, read_at)`` rows, oldest first."""
        last: dict[tuple[str, str], tuple[str, str]] = {}
        read_ok: set[tuple[str, str]] = set()
        for offer_id, run_key, status, read_at in rows:
            last[(offer_id, run_key)] = (status, read_at)
            if status == ReadStatus.OK.value:
                read_ok.add((offer_id, run_key))
        return cls(MappingProxyType(last), frozenset(read_ok))


def _is_due(offer_id: str, latest: _Latest | None, reads: _TopReads, retry_before: str) -> bool:
    """Whether the sweep should hand this Offer to the resolver.

    With no attempt; with an ``employer_unreachable`` one stored before ``retry_before``; or
    with ``candidates_found`` and no ``ok`` read of its top candidate, when that candidate was
    never read or its last read is ``unreachable`` and was stored before ``retry_before``.
    """
    if latest is None:
        return True
    if latest.status == ResolutionStatus.EMPLOYER_UNREACHABLE.value:
        return latest.at < retry_before
    if latest.status != ResolutionStatus.CANDIDATES_FOUND.value:
        return False
    key = (offer_id, latest.run_key)
    if key in reads.read_ok:
        return False
    last = reads.last.get(key)
    return last is None or (last[0] == ReadStatus.UNREACHABLE.value and last[1] < retry_before)


def _system_clock() -> datetime:
    return datetime.now(UTC)


def _to_candidate(row: ResolutionCandidateRow) -> Candidate:
    return Candidate(row.rank, row.title, row.location, row.url, row.similarity)


def to_attempt(
    row: ResolutionAttemptRow, candidates: tuple[ResolutionCandidateRow, ...]
) -> ResolutionAttempt:
    """Rebuild the stored attempt from ``row`` and its candidate rows.

    Raises:
        StoreError: The row does not hold a valid attempt. The message names no content.
    """
    try:
        return ResolutionAttempt(
            offer_id=UUID(row.offer_id),
            run_key=row.run_key,
            input_hash=row.input_hash,
            employer=row.employer,
            status=ResolutionStatus(row.status),
            cause=row.cause,
            postings_seen=row.postings_seen,
            created_at=row.created_at,
            candidates=tuple(_to_candidate(c) for c in sorted(candidates, key=lambda c: c.rank)),
        )
    except ValueError as err:
        raise StoreError(_ROW_INVALID) from err


class StoreResolutions:
    """Appends resolution attempts with their candidates and reads them back."""

    def __init__(self, sessions: StoreSessions, *, clock: Clock = _system_clock) -> None:
        """Bind the repository to the store's sessions.

        Args:
            sessions: The :class:`StoreSessions` whose unit of work reads and writes.
            clock: Returns the current UTC time, for ``created_at``.
        """
        self._sessions = sessions
        self._clock = clock

    def add_attempt(
        self, attempt: NewResolutionAttempt, candidates: tuple[Candidate, ...]
    ) -> ResolutionAttempt:
        """Append ``attempt`` and its ``candidates`` in one unit of work.

        Raises:
            StoreUnavailable: The database could not be written.
            StoreError: Any other failure, a run key already stored included; nothing was
                written.
        """
        attempt_id = str(uuid7())
        row = ResolutionAttemptRow(
            id=attempt_id,
            offer_id=str(attempt.offer_id),
            run_key=attempt.run_key,
            input_hash=attempt.input_hash,
            employer=attempt.employer,
            status=attempt.status.value,
            cause=attempt.cause,
            postings_seen=attempt.postings_seen,
            created_at=format_timestamp(self._clock()),
        )
        rows = tuple(
            ResolutionCandidateRow(
                id=str(uuid7()),
                attempt_id=attempt_id,
                rank=candidate.rank,
                title=candidate.title,
                location=candidate.location,
                url=candidate.url,
                similarity=candidate.similarity,
            )
            for candidate in candidates
        )
        try:
            with self._sessions.unit_of_work(immediate=True) as uow:
                uow.session.add(row)
                uow.session.flush()  # the attempt before the candidates that reference it
                uow.session.add_all(rows)
                uow.session.flush()
                stored = to_attempt(row, rows)
                uow.commit()
                return stored
        except StoreError:
            raise
        except OperationalError as err:
            raise StoreUnavailable(_WRITE_FAILED) from err
        except SQLAlchemyError as err:
            raise StoreError(_WRITE_FAILED) from err

    def exists(self, run_key: str) -> bool:
        """Whether an attempt with ``run_key`` is stored."""
        statement = select(ResolutionAttemptRow.id).where(ResolutionAttemptRow.run_key == run_key)
        try:
            with self._sessions.unit_of_work() as uow:
                return uow.session.scalars(statement.limit(1)).first() is not None
        except OperationalError as err:
            raise StoreUnavailable(_READ_FAILED) from err
        except SQLAlchemyError as err:
            raise StoreError(_READ_FAILED) from err

    def due(self, threshold: int, retry_before: str) -> list[UUID]:
        """The Offers to resolve or whose top candidate to read, in stored order (see the port)."""
        scores = select(OfferScoreRow.offer_id, OfferScoreRow.score).order_by(
            OfferScoreRow.created_at, OfferScoreRow.id
        )
        attempts = select(
            ResolutionAttemptRow.offer_id,
            ResolutionAttemptRow.run_key,
            ResolutionAttemptRow.status,
            ResolutionAttemptRow.created_at,
        ).order_by(ResolutionAttemptRow.id)
        reads = (
            select(
                PostingReadRow.offer_id,
                PostingReadRow.run_key,
                PostingReadRow.status,
                PostingReadRow.read_at,
            )
            .where(PostingReadRow.rank == TOP_RANK)
            .order_by(PostingReadRow.id)
        )
        try:
            with self._sessions.unit_of_work() as uow:
                session = uow.session
                latest_score = {row.offer_id: row.score for row in session.execute(scores)}
                latest_attempt = {
                    row.offer_id: _Latest(row.run_key, row.status, row.created_at)
                    for row in session.execute(attempts)
                }
                top_reads = _TopReads.of(session.execute(reads))
                ids = list(session.scalars(select(OfferRow.id).order_by(OfferRow.display_no)))
        except OperationalError as err:
            raise StoreUnavailable(_READ_FAILED) from err
        except SQLAlchemyError as err:
            raise StoreError(_READ_FAILED) from err
        try:
            return [
                UUID(value)
                for value in ids
                if latest_score.get(value, -1) >= threshold
                and _is_due(value, latest_attempt.get(value), top_reads, retry_before)
            ]
        except ValueError as err:
            raise StoreError(_ROW_INVALID) from err

    def latest_for_offer(self, offer_id: UUID) -> ResolutionAttempt | None:
        """The Offer's last written attempt with its candidates, or ``None``."""
        latest = (
            select(ResolutionAttemptRow)
            .where(ResolutionAttemptRow.offer_id == str(offer_id))
            .order_by(ResolutionAttemptRow.id.desc())
            .limit(1)
        )
        try:
            with self._sessions.unit_of_work() as uow:
                row = uow.session.scalars(latest).first()
                if row is None:
                    return None
                candidates = uow.session.scalars(
                    select(ResolutionCandidateRow).where(
                        ResolutionCandidateRow.attempt_id == row.id
                    )
                ).all()
                return to_attempt(row, tuple(candidates))
        except StoreError:
            raise
        except OperationalError as err:
            raise StoreUnavailable(_READ_FAILED) from err
        except SQLAlchemyError as err:
            raise StoreError(_READ_FAILED) from err


# mypy --strict checks here that the store satisfies the port.
_RESOLUTIONS_PORT: Final[type[ResolutionRepository]] = StoreResolutions
