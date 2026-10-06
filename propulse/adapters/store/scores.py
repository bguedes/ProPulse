"""The Scores store: ``offer_scores`` (story 2.4).

:class:`StoreScores` implements :class:`propulse.ports.scoring.ScoreRepository` on the domain
unit of work. Rows are append-only (migration ``0007`` triggers), one per scoring run. Ids are
UUIDv7, strictly increasing within the process; an Offer's latest row is the one created last,
the id breaking a tie.
"""

from collections.abc import Callable, Iterable, Mapping
from datetime import UTC, datetime
from typing import Final
from uuid import UUID

from pydantic import TypeAdapter, ValidationError
from sqlalchemy import ForeignKey, Integer, Select, Text, func, select
from sqlalchemy.exc import OperationalError, SQLAlchemyError
from sqlalchemy.orm import Mapped, mapped_column

from propulse.adapters.store.audit_log import StoreBase
from propulse.adapters.store.criteria import CriteriaVersionRow
from propulse.adapters.store.inputs import InputVersionRow
from propulse.adapters.store.offer_text import (
    TextRow,
    descriptions,
    is_thin,
    row_text_hash,
    text_rows,
)
from propulse.adapters.store.sessions import StoreSessions
from propulse.domain.ids import uuid7
from propulse.domain.scorable import hash_matches_text
from propulse.domain.scoring import NewOfferScore, OfferScore
from propulse.observability import format_timestamp
from propulse.ports.errors import StoreError, StoreUnavailable
from propulse.ports.scoring import ScoreRepository

type Clock = Callable[[], datetime]

_READ_FAILED: Final = "the store failed to read the Scores"
_WRITE_FAILED: Final = "the store failed to write the Score"
_ROW_INVALID: Final = "an offer_scores row could not be read back"
_WORDS: Final = TypeAdapter(tuple[str, ...])
"""``matched``, ``missed`` and ``required_languages`` are JSON lists of strings."""


class OfferScoreRow(StoreBase):
    """One ``offer_scores`` row."""

    __tablename__ = "offer_scores"

    id: Mapped[str] = mapped_column(Text, primary_key=True)
    run_key: Mapped[str] = mapped_column(Text, unique=True)
    cache_key: Mapped[str] = mapped_column(Text)
    offer_id: Mapped[str] = mapped_column(Text, ForeignKey("offers.id"))
    score: Mapped[int] = mapped_column(Integer)
    rationale: Mapped[str] = mapped_column(Text)
    matched: Mapped[str] = mapped_column(Text)
    missed: Mapped[str] = mapped_column(Text)
    required_languages: Mapped[str] = mapped_column(Text)
    target_language: Mapped[str] = mapped_column(Text)
    prompt_version: Mapped[str] = mapped_column(Text)
    criteria_version: Mapped[int] = mapped_column(Integer)
    cv_version: Mapped[int] = mapped_column(Integer)
    created_at: Mapped[str] = mapped_column(Text)
    text_hash: Mapped[str | None] = mapped_column(Text, nullable=True)


_OLDEST_FIRST: Final = (OfferScoreRow.created_at, OfferScoreRow.id)
"""Rows by creation time, then id: the last one per Offer is its current Score."""


type _Latest = tuple[int, int, str | None]
"""A latest row's ``(criteria_version, cv_version, text_hash)``."""


def _stale(latest: _Latest | None, criteria: int | None, cv: int | None) -> bool:
    """Whether a latest row is missing or used an older criteria or CV version."""
    if latest is None:
        return True
    return (criteria is not None and latest[0] != criteria) or (cv is not None and latest[1] != cv)


def _text_changed(row: TextRow, scored: str | None, described: Mapping[str, str | None]) -> bool:
    """Whether the latest Score judged another text than ``row``'s (quick fix QF-2)."""
    current = row_text_hash(row, described.get(row.id))
    return not hash_matches_text(scored, current, described=row.described)


def _system_clock() -> datetime:
    return datetime.now(UTC)


def _dump(words: tuple[str, ...]) -> str:
    return _WORDS.dump_json(words).decode()


def to_score(row: OfferScoreRow) -> OfferScore:
    """Rebuild the stored Score from ``row``.

    Raises:
        StoreError: The row does not hold a valid Score. The message names no content.
    """
    try:
        return OfferScore(
            run_key=row.run_key,
            cache_key=row.cache_key,
            offer_id=UUID(row.offer_id),
            score=row.score,
            rationale=row.rationale,
            matched=_WORDS.validate_json(row.matched),
            missed=_WORDS.validate_json(row.missed),
            required_languages=_WORDS.validate_json(row.required_languages),
            target_language=row.target_language,  # validated by the model
            prompt_version=row.prompt_version,
            criteria_version=row.criteria_version,
            cv_version=row.cv_version,
            created_at=row.created_at,
            text_hash=row.text_hash,
        )
    except (ValidationError, ValueError) as err:
        raise StoreError(_ROW_INVALID) from err


class StoreScores:
    """Appends scoring runs and reads each Offer's latest."""

    def __init__(self, sessions: StoreSessions, *, clock: Clock = _system_clock) -> None:
        """Bind the repository to the store's sessions.

        Args:
            sessions: The :class:`StoreSessions` whose unit of work reads and writes.
            clock: Returns the current UTC time, for ``created_at``.
        """
        self._sessions = sessions
        self._clock = clock

    def add(self, score: NewOfferScore) -> OfferScore:
        """Append ``score``, dated now.

        Raises:
            StoreUnavailable: The database could not be written.
            StoreError: Any other failure, a run key already stored included; nothing was
                written.
        """
        row = OfferScoreRow(
            id=str(uuid7()),
            run_key=score.run_key,
            cache_key=score.cache_key,
            offer_id=str(score.offer_id),
            score=score.score,
            rationale=score.rationale,
            matched=_dump(score.matched),
            missed=_dump(score.missed),
            required_languages=_dump(score.required_languages),
            target_language=score.target_language,
            prompt_version=score.prompt_version,
            criteria_version=score.criteria_version,
            cv_version=score.cv_version,
            created_at=format_timestamp(self._clock()),
            text_hash=score.text_hash,
        )
        try:
            with self._sessions.unit_of_work() as uow:
                uow.session.add(row)
                uow.session.flush()
                stored = to_score(row)
                uow.commit()
                return stored
        except StoreError:
            raise
        except OperationalError as err:
            raise StoreUnavailable(_WRITE_FAILED) from err
        except SQLAlchemyError as err:
            raise StoreError(_WRITE_FAILED) from err

    def latest_cached(self, cache_key: str) -> OfferScore | None:
        """The latest row whose cache key is ``cache_key``, or ``None``."""
        statement = (
            select(OfferScoreRow)
            .where(OfferScoreRow.cache_key == cache_key)
            .order_by(OfferScoreRow.created_at.desc(), OfferScoreRow.id.desc())
            .limit(1)
        )
        rows = self._read(statement)
        return rows[0] if rows else None

    def first_scored_at(self, offer_id: UUID, text_hash: str) -> str | None:
        """When the Offer's text hashed ``text_hash`` was first scored, or ``None`` (story 9.4).

        Overnight generation reads it to place a job stored before jobs carried a text hash.
        """
        statement = (
            select(OfferScoreRow)
            .where(OfferScoreRow.offer_id == str(offer_id), OfferScoreRow.text_hash == text_hash)
            .order_by(*_OLDEST_FIRST)
            .limit(1)
        )
        rows = self._read(statement)
        return rows[0].created_at if rows else None

    def current(self, offer_ids: Iterable[UUID]) -> dict[UUID, OfferScore]:
        """Each given Offer's latest row, by Offer id; an unscored Offer is absent."""
        wanted = [str(offer_id) for offer_id in offer_ids]
        if not wanted:
            return {}
        statement = (
            select(OfferScoreRow).where(OfferScoreRow.offer_id.in_(wanted)).order_by(*_OLDEST_FIRST)
        )
        return {score.offer_id: score for score in self._read(statement)}  # the last one wins

    def stale_or_unscored(self) -> list[UUID]:
        """The Offers without a row, or whose latest row used an older criteria or CV version.

        The current versions are the highest stored ones; without any, only the unscored
        Offers count. Quick fix QF-2: an Offer with too little text to score is left out, the
        Scorer would only skip it again; an Offer whose latest Score judged another text (a
        guess on its snippet, before a hydration) is stale, so a lost or failed re-score is
        tried again. No description is loaded except those of described Offers whose latest
        Score carries a text hash. Ordered by ``display_no``: the order they were stored.
        """
        scores = select(
            OfferScoreRow.offer_id,
            OfferScoreRow.criteria_version,
            OfferScoreRow.cv_version,
            OfferScoreRow.text_hash,
        ).order_by(*_OLDEST_FIRST)
        try:
            with self._sessions.unit_of_work() as uow:
                session = uow.session
                criteria = session.scalar(select(func.max(CriteriaVersionRow.version)))
                cv = session.scalar(select(func.max(InputVersionRow.version)))
                latest: dict[str, _Latest] = {
                    row[0]: (row[1], row[2], row[3]) for row in session.execute(scores)
                }
                rows = [row for row in text_rows(session) if not is_thin(row)]
                hashed = [
                    row.id for row in rows if row.described and latest.get(row.id, (0, 0, None))[2]
                ]
                described = descriptions(session, hashed)
        except OperationalError as err:
            raise StoreUnavailable(_READ_FAILED) from err
        except SQLAlchemyError as err:
            raise StoreError(_READ_FAILED) from err
        try:
            return [
                UUID(row.id)
                for row in rows
                if _stale(found := latest.get(row.id), criteria, cv)
                or (found is not None and _text_changed(row, found[2], described))
            ]
        except ValueError as err:
            raise StoreError(_ROW_INVALID) from err

    def _read(self, statement: Select[tuple[OfferScoreRow]]) -> list[OfferScore]:
        try:
            with self._sessions.unit_of_work() as uow:
                return [to_score(row) for row in uow.session.scalars(statement)]
        except StoreError:
            raise
        except OperationalError as err:
            raise StoreUnavailable(_READ_FAILED) from err
        except SQLAlchemyError as err:
            raise StoreError(_READ_FAILED) from err


# mypy --strict checks here that the store satisfies the port.
_SCORES_PORT: Final[type[ScoreRepository]] = StoreScores
