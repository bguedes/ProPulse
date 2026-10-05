"""The posting reads store: ``posting_reads`` (story 8.4a).

:class:`StorePostingReads` implements :class:`propulse.ports.postings.PostingReadRepository` on
the domain unit of work. Rows are append-only (migration ``0024`` triggers). A candidate's
latest read is its highest id (UUIDv7, so the last written). The Offer is never written.
Story 8.4b reads every ``ok`` read of a list of Offers at once. Story 9.3 (migration ``0037``)
keeps the posting's publication day when its source gave one (``published_on``).
"""

from collections.abc import Callable, Collection, Iterator
from datetime import UTC, datetime
from typing import Final
from uuid import UUID

from sqlalchemy import ForeignKey, Integer, Select, Text, select
from sqlalchemy.exc import OperationalError, SQLAlchemyError
from sqlalchemy.orm import Mapped, mapped_column

from propulse.adapters.store.audit_log import StoreBase
from propulse.adapters.store.sessions import StoreSessions
from propulse.domain.ids import uuid7
from propulse.domain.postings import PostingRead, ReadStatus, StoredPostingRead
from propulse.observability import format_timestamp
from propulse.ports.errors import StoreError, StoreUnavailable
from propulse.ports.postings import PostingReadRepository

type Clock = Callable[[], datetime]

_READ_FAILED: Final = "the store failed to read the posting reads"
_WRITE_FAILED: Final = "the store failed to record the posting read"
_ROW_INVALID: Final = "a posting_reads row could not be read back"
CHUNK: Final = 500
"""The most Offer ids one ``IN`` list carries."""


class PostingReadRow(StoreBase):
    """One ``posting_reads`` row."""

    __tablename__ = "posting_reads"

    id: Mapped[str] = mapped_column(Text, primary_key=True)
    offer_id: Mapped[str] = mapped_column(Text, ForeignKey("offers.id"))
    run_key: Mapped[str] = mapped_column(Text)
    rank: Mapped[int] = mapped_column(Integer)
    url: Mapped[str] = mapped_column(Text)
    status: Mapped[str] = mapped_column(Text)
    cause: Mapped[str | None] = mapped_column(Text, nullable=True)
    description: Mapped[str | None] = mapped_column(Text, nullable=True)
    apply_url: Mapped[str | None] = mapped_column(Text, nullable=True)
    description_length: Mapped[int] = mapped_column(Integer)
    read_at: Mapped[str] = mapped_column(Text)
    published_on: Mapped[str | None] = mapped_column(Text, nullable=True)


def _system_clock() -> datetime:
    return datetime.now(UTC)


def to_posting_read(row: PostingReadRow) -> StoredPostingRead:
    """Rebuild the stored read from ``row``.

    Raises:
        StoreError: The row does not hold a valid read. The message names no content.
    """
    try:
        return StoredPostingRead(
            offer_id=UUID(row.offer_id),
            run_key=row.run_key,
            rank=row.rank,
            read=PostingRead(
                url=row.url,
                status=ReadStatus(row.status),
                cause=row.cause,
                description=row.description,
                apply_url=row.apply_url,
                published=row.published_on,
            ),
            read_at=row.read_at,
            id=UUID(row.id),
        )
    except ValueError as err:
        raise StoreError(_ROW_INVALID) from err


class StorePostingReads:
    """Appends posting reads and reads them back."""

    def __init__(self, sessions: StoreSessions, *, clock: Clock = _system_clock) -> None:
        """Bind the repository to the store's sessions.

        Args:
            sessions: The :class:`StoreSessions` whose unit of work reads and writes.
            clock: Returns the current UTC time, for ``read_at``.
        """
        self._sessions = sessions
        self._clock = clock

    def add(self, offer_id: UUID, run_key: str, rank: int, read: PostingRead) -> StoredPostingRead:
        """Append ``read`` (see the port).

        Raises:
            StoreUnavailable: The database could not be written.
            StoreError: Any other failure; nothing was written.
        """
        row = PostingReadRow(
            id=str(uuid7()),
            offer_id=str(offer_id),
            run_key=run_key,
            rank=rank,
            url=read.url,
            status=read.status.value,
            cause=read.cause,
            description=read.description,
            apply_url=read.apply_url,
            description_length=read.description_length,
            read_at=format_timestamp(self._clock()),
            published_on=read.published,
        )
        try:
            with self._sessions.unit_of_work(immediate=True) as uow:
                uow.session.add(row)
                uow.session.flush()
                stored = to_posting_read(row)
                uow.commit()
                return stored
        except StoreError:
            raise
        except OperationalError as err:
            raise StoreUnavailable(_WRITE_FAILED) from err
        except SQLAlchemyError as err:
            raise StoreError(_WRITE_FAILED) from err

    def latest_ok_for(self, offer_id: UUID, run_key: str, rank: int) -> StoredPostingRead | None:
        """The candidate's last ``ok`` read, or ``None`` (see the port)."""
        statement = _of(offer_id, run_key, rank).where(PostingReadRow.status == ReadStatus.OK)
        return self._first(statement)

    def latest_for(self, offer_id: UUID, run_key: str, rank: int) -> StoredPostingRead | None:
        """The candidate's last read, or ``None`` (see the port)."""
        return self._first(_of(offer_id, run_key, rank))

    def ok_for_offers(self, offer_ids: Collection[UUID]) -> list[StoredPostingRead]:
        """Every ``ok`` read of those Offers, oldest first (see the port)."""
        found: list[StoredPostingRead] = []
        try:
            with self._sessions.unit_of_work() as uow:
                for chunk in _chunks(sorted(str(offer_id) for offer_id in offer_ids)):
                    statement = (
                        select(PostingReadRow)
                        .where(
                            PostingReadRow.offer_id.in_(chunk),
                            PostingReadRow.status == ReadStatus.OK,
                        )
                        .order_by(PostingReadRow.id)
                    )
                    found.extend(to_posting_read(row) for row in uow.session.scalars(statement))
        except StoreError:
            raise
        except OperationalError as err:
            raise StoreUnavailable(_READ_FAILED) from err
        except SQLAlchemyError as err:
            raise StoreError(_READ_FAILED) from err
        return sorted(found, key=lambda stored: stored.id)

    def _first(self, statement: Select[tuple[PostingReadRow]]) -> StoredPostingRead | None:
        try:
            with self._sessions.unit_of_work() as uow:
                row = uow.session.scalars(statement.order_by(PostingReadRow.id.desc())).first()
                return None if row is None else to_posting_read(row)
        except StoreError:
            raise
        except OperationalError as err:
            raise StoreUnavailable(_READ_FAILED) from err
        except SQLAlchemyError as err:
            raise StoreError(_READ_FAILED) from err


def _chunks(values: list[str]) -> Iterator[list[str]]:
    """``values`` in slices of at most :data:`CHUNK` (SQLite bounds a statement's parameters)."""
    for start in range(0, len(values), CHUNK):
        yield values[start : start + CHUNK]


def _of(offer_id: UUID, run_key: str, rank: int) -> Select[tuple[PostingReadRow]]:
    """The reads of the candidate ``rank`` of the attempt ``run_key`` of ``offer_id``."""
    return select(PostingReadRow).where(
        PostingReadRow.offer_id == str(offer_id),
        PostingReadRow.run_key == run_key,
        PostingReadRow.rank == rank,
    )


# mypy --strict checks here that the store satisfies the port.
_POSTINGS_PORT: Final[type[PostingReadRepository]] = StorePostingReads
