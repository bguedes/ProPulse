"""The resolution attempts store: ``resolution_attempts``, ``resolution_candidates`` (8.3b).

:class:`StoreResolutions` implements :class:`propulse.ports.resolution.ResolutionRepository` on
the domain unit of work. Rows are append-only (migration ``0023`` triggers). An attempt and its
candidates are written in one ``BEGIN IMMEDIATE`` unit of work; a run key already stored is
refused by the unique index and nothing is written. An Offer's latest attempt is its highest
id (UUIDv7, so the last written). :meth:`StoreResolutions.due` reads, for the resolution
worker's sweep, the Offers whose latest Score reaches a threshold, or whose text is too thin to
score whatever their Score (quick fix QF-2), and that have no attempt or
an ``employer_unreachable`` one old enough to retry, or whose latest attempt found candidates
and whose first undecided candidate has no ``ok`` read yet: never read, or last read
``unreachable`` long enough ago to retry (stories 8.4a, 8.4b). "Undecided" reads the match
decisions (``posting_match_decisions``) in the same unit of work.
"""

from collections.abc import Callable, Collection, Iterable, Mapping
from dataclasses import dataclass
from datetime import UTC, datetime
from types import MappingProxyType
from typing import Final
from uuid import UUID

from sqlalchemy import ForeignKey, Integer, Row, Text, select
from sqlalchemy.exc import OperationalError, SQLAlchemyError
from sqlalchemy.orm import Mapped, Session, mapped_column

from propulse.adapters.store.audit_log import StoreBase
from propulse.adapters.store.offer_text import is_thin, text_rows
from propulse.adapters.store.posting_matches import PostingMatchDecisionRow, to_decision
from propulse.adapters.store.postings import CHUNK, PostingReadRow
from propulse.adapters.store.scores import OfferScoreRow
from propulse.adapters.store.sessions import StoreSessions
from propulse.domain.ids import uuid7
from propulse.domain.posting_match import MatchDecision, first_undecided
from propulse.domain.postings import ReadStatus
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

    attempt_id: str
    run_key: str
    status: str
    at: str


type _ReadKey = tuple[str, str, int]
"""A candidate's reads: ``(offer_id, run_key, rank)``."""


@dataclass(frozen=True)
class _Reads:
    """The candidates' reads, by :data:`_ReadKey`: the last one and whether any is ok."""

    last: Mapping[_ReadKey, tuple[str, str]]
    read_ok: frozenset[_ReadKey]

    @classmethod
    def of(cls, rows: Iterable[Row[tuple[str, str, int, str, str]]]) -> "_Reads":
        """From the reads' ``(offer_id, run_key, rank, status, read_at)`` rows, oldest first."""
        last: dict[_ReadKey, tuple[str, str]] = {}
        read_ok: set[_ReadKey] = set()
        for offer_id, run_key, rank, status, read_at in rows:
            last[(offer_id, run_key, rank)] = (status, read_at)
            if status == ReadStatus.OK.value:
                read_ok.add((offer_id, run_key, rank))
        return cls(MappingProxyType(last), frozenset(read_ok))


@dataclass(frozen=True)
class _Sweep:
    """What the sweep reads besides the attempts: candidates, decisions and reads."""

    candidates: Mapping[str, tuple[Candidate, ...]]
    """The latest attempts' candidates, by attempt id."""
    decisions: Mapping[str, tuple[MatchDecision, ...]]
    """The match decisions, by Offer id."""
    reads: _Reads


def _is_due(offer_id: str, latest: _Latest | None, sweep: _Sweep, retry_before: str) -> bool:
    """Whether the sweep should hand this Offer to the resolver.

    With no attempt; with an ``employer_unreachable`` one stored before ``retry_before``; or
    with ``candidates_found`` and no ``ok`` read of its first undecided candidate, when that
    candidate was never read or its last read is ``unreachable`` and was stored before
    ``retry_before``.
    """
    if latest is None:
        return True
    if latest.status == ResolutionStatus.EMPLOYER_UNREACHABLE.value:
        return latest.at < retry_before
    if latest.status != ResolutionStatus.CANDIDATES_FOUND.value:
        return False
    candidate = first_undecided(
        latest.run_key,
        sweep.candidates.get(latest.attempt_id, ()),
        sweep.decisions.get(offer_id, ()),
    )
    if candidate is None:
        return False
    key = (offer_id, latest.run_key, candidate.rank)
    if key in sweep.reads.read_ok:
        return False
    last = sweep.reads.last.get(key)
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

    def due(
        self,
        threshold: int,
        retry_before: str,
        declared: Callable[[str], bool] | None = None,
    ) -> list[UUID]:
        """The Offers to resolve or whose next candidate to read, in stored order (see the port).

        No description is loaded: whether one is present is decided in SQL, and the thin rule
        runs only on the undescribed Offers of a declared company.
        """
        scores = select(OfferScoreRow.offer_id, OfferScoreRow.score).order_by(
            OfferScoreRow.created_at, OfferScoreRow.id
        )
        attempts = select(
            ResolutionAttemptRow.id,
            ResolutionAttemptRow.offer_id,
            ResolutionAttemptRow.run_key,
            ResolutionAttemptRow.status,
            ResolutionAttemptRow.created_at,
        ).order_by(ResolutionAttemptRow.id)
        reads = select(
            PostingReadRow.offer_id,
            PostingReadRow.run_key,
            PostingReadRow.rank,
            PostingReadRow.status,
            PostingReadRow.read_at,
        ).order_by(PostingReadRow.id)
        try:
            with self._sessions.unit_of_work() as uow:
                session = uow.session
                latest_score = {row.offer_id: row.score for row in session.execute(scores)}
                latest_attempt = {
                    row.offer_id: _Latest(row.id, row.run_key, row.status, row.created_at)
                    for row in session.execute(attempts)
                }
                sweep = _Sweep(
                    candidates=_candidates_of(session, latest_attempt.values()),
                    decisions=_decisions_of(session),
                    reads=_Reads.of(session.execute(reads)),
                )
                eligible = [
                    row.id
                    for row in text_rows(session)
                    if (declared is None or declared(row.company))
                    and (latest_score.get(row.id, -1) >= threshold or is_thin(row))
                ]
        except StoreError:
            raise
        except OperationalError as err:
            raise StoreUnavailable(_READ_FAILED) from err
        except SQLAlchemyError as err:
            raise StoreError(_READ_FAILED) from err
        try:
            return [
                UUID(value)
                for value in eligible
                if _is_due(value, latest_attempt.get(value), sweep, retry_before)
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

    def by_run_keys(self, run_keys: Collection[str]) -> Mapping[str, ResolutionAttempt]:
        """Each attempt stored under one of ``run_keys``, with its candidates (see the port)."""
        keys = sorted(set(run_keys))
        found: dict[str, ResolutionAttemptRow] = {}
        candidates: dict[str, list[ResolutionCandidateRow]] = {}
        try:
            with self._sessions.unit_of_work() as uow:
                for start in range(0, len(keys), CHUNK):
                    rows = uow.session.scalars(
                        select(ResolutionAttemptRow).where(
                            ResolutionAttemptRow.run_key.in_(keys[start : start + CHUNK])
                        )
                    )
                    found.update({row.run_key: row for row in rows})
                attempt_ids = sorted(row.id for row in found.values())
                for start in range(0, len(attempt_ids), CHUNK):
                    for candidate in uow.session.scalars(
                        select(ResolutionCandidateRow).where(
                            ResolutionCandidateRow.attempt_id.in_(
                                attempt_ids[start : start + CHUNK]
                            )
                        )
                    ):
                        candidates.setdefault(candidate.attempt_id, []).append(candidate)
                attempts = {
                    key: to_attempt(row, tuple(candidates.get(row.id, ())))
                    for key, row in found.items()
                }
        except StoreError:
            raise
        except ValueError as err:
            raise StoreError(_ROW_INVALID) from err
        except OperationalError as err:
            raise StoreUnavailable(_READ_FAILED) from err
        except SQLAlchemyError as err:
            raise StoreError(_READ_FAILED) from err
        return MappingProxyType(attempts)

    def latest_for_offers(self, offer_ids: Collection[UUID]) -> Mapping[UUID, ResolutionAttempt]:
        """Each Offer's last written attempt with its candidates; one without none is absent."""
        ids = sorted(str(offer_id) for offer_id in offer_ids)
        latest: dict[str, ResolutionAttemptRow] = {}
        candidates: dict[str, list[ResolutionCandidateRow]] = {}
        try:
            with self._sessions.unit_of_work() as uow:
                for start in range(0, len(ids), CHUNK):
                    chunk = ids[start : start + CHUNK]
                    rows = uow.session.scalars(
                        select(ResolutionAttemptRow)
                        .where(ResolutionAttemptRow.offer_id.in_(chunk))
                        .order_by(ResolutionAttemptRow.id)
                    )
                    latest.update({row.offer_id: row for row in rows})
                attempt_ids = sorted(row.id for row in latest.values())
                for start in range(0, len(attempt_ids), CHUNK):
                    chunk = attempt_ids[start : start + CHUNK]
                    for candidate in uow.session.scalars(
                        select(ResolutionCandidateRow).where(
                            ResolutionCandidateRow.attempt_id.in_(chunk)
                        )
                    ):
                        candidates.setdefault(candidate.attempt_id, []).append(candidate)
                attempts = {
                    UUID(offer_id): to_attempt(row, tuple(candidates.get(row.id, ())))
                    for offer_id, row in latest.items()
                }
        except StoreError:
            raise
        except ValueError as err:
            raise StoreError(_ROW_INVALID) from err
        except OperationalError as err:
            raise StoreUnavailable(_READ_FAILED) from err
        except SQLAlchemyError as err:
            raise StoreError(_READ_FAILED) from err
        return MappingProxyType(attempts)


def _candidates_of(
    session: Session, latest: Iterable[_Latest]
) -> Mapping[str, tuple[Candidate, ...]]:
    """The candidates of the latest attempts that found some, by attempt id."""
    found = sorted(
        item.attempt_id for item in latest if item.status == ResolutionStatus.CANDIDATES_FOUND.value
    )
    by_attempt: dict[str, list[Candidate]] = {}
    for start in range(0, len(found), CHUNK):
        rows = session.scalars(
            select(ResolutionCandidateRow).where(
                ResolutionCandidateRow.attempt_id.in_(found[start : start + CHUNK])
            )
        )
        for row in rows:
            by_attempt.setdefault(row.attempt_id, []).append(_to_candidate(row))
    return MappingProxyType({key: tuple(value) for key, value in by_attempt.items()})


def _decisions_of(session: Session) -> Mapping[str, tuple[MatchDecision, ...]]:
    """Every match decision, by Offer id, oldest first."""
    by_offer: dict[str, list[MatchDecision]] = {}
    rows = session.scalars(select(PostingMatchDecisionRow).order_by(PostingMatchDecisionRow.id))
    for row in rows:
        by_offer.setdefault(row.offer_id, []).append(to_decision(row))
    return MappingProxyType({key: tuple(value) for key, value in by_offer.items()})


# mypy --strict checks here that the store satisfies the port.
_RESOLUTIONS_PORT: Final[type[ResolutionRepository]] = StoreResolutions
