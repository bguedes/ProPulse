"""The ``offers`` store (stories 2.3 and 2.10).

:class:`StoreOffers` implements :class:`propulse.ports.offers.OfferRepository` on the domain
unit of work. An add first looks for a duplicate, on (``source``, ``native_id``) then on the
fingerprint, and returns it without writing. Otherwise the next ``display_no`` is read and the
row inserted in the same unit of work, opened with ``BEGIN IMMEDIATE`` now that background
writers exist (the Watcher and the Scorer, story 2.3): the write lock is taken before the
look-up, so no other writer can slip in between. Adds are serialised within the process (one
lock for every instance, so SQLite never has to refuse a lock upgrade between them). A unique
violation on a deduplication key, raised by another writer, is read back as a duplicate; a
``display_no`` clash, unreachable while the serving process is the only writer (AD-13),
surfaces as :class:`StoreError`.

:meth:`StoreOffers.set_dream` sets Bruno's dream flag (story 2.6) in one ``BEGIN IMMEDIATE``
unit of work and says whether it changed.

Hydration (story 3.2): an add carrying text that finds a ``snippet_only`` duplicate upgrades it
in the same unit of work (its description, its hydration, its apply URL when given), and
:meth:`StoreOffers.hydrate` sets an existing Offer's text in one ``BEGIN IMMEDIATE`` unit. An
Offer's first hydration, and the creation of an Offer already hydrated, create its
``identified`` Application in that same unit of work (:func:`ensure_application`).

Quick fix QF-1: :meth:`StoreOffers.list` leaves out every Offer whose latest ``hidden_offers``
marker is ``hidden`` (:data:`VISIBLE`); :meth:`StoreOffers.get` and
:meth:`StoreOffers.get_by_display_no` still find it, with ``is_hidden`` set, and deduplication
still sees it.
"""

import threading
from collections.abc import Callable
from datetime import UTC, date, datetime
from typing import Final
from uuid import UUID

from pydantic import ValidationError
from sqlalchemy import (
    CheckConstraint,
    ForeignKey,
    Integer,
    Select,
    Text,
    func,
    or_,
    select,
)
from sqlalchemy.exc import IntegrityError, OperationalError, SQLAlchemyError
from sqlalchemy.orm import Mapped, Session, mapped_column

from propulse.adapters.store.append_only import HIDDEN_ACTION_CHECK, HIDDEN_REASON_CHECK
from propulse.adapters.store.applications import ensure_application
from propulse.adapters.store.audit_log import StoreBase
from propulse.adapters.store.sessions import StoreSessions
from propulse.domain.adaptation import HYDRATED
from propulse.domain.hidden import HIDDEN, UNHIDDEN
from propulse.domain.ids import uuid7
from propulse.domain.offers import (
    Hydration,
    Offer,
    OfferAddOutcome,
    OfferHydration,
    RawOffer,
    fingerprint,
)
from propulse.observability import format_timestamp
from propulse.ports.errors import StoreError, StoreUnavailable
from propulse.ports.offers import HydrationReverter, OfferRepository

type Clock = Callable[[], datetime]

_READ_FAILED: Final = "the store failed to read the Offers"
_WRITE_FAILED: Final = "the store failed to write the Offer"
_ROW_INVALID: Final = "an offers row could not be read back"
_CONFLICT_UNRESOLVED: Final = "the Offer conflicted with a stored one that could not be read back"
_ADDING: Final = threading.Lock()
"""Serialises every add of this process: the look-up, the numbering and the insert."""


class OfferRow(StoreBase):
    """One ``offers`` row."""

    __tablename__ = "offers"

    id: Mapped[str] = mapped_column(Text, primary_key=True)
    display_no: Mapped[int] = mapped_column(Integer, unique=True)
    source: Mapped[str] = mapped_column(Text)
    native_id: Mapped[str] = mapped_column(Text)
    title: Mapped[str] = mapped_column(Text)
    company: Mapped[str] = mapped_column(Text)
    location: Mapped[str | None] = mapped_column(Text, nullable=True)
    posted_date: Mapped[str | None] = mapped_column(Text, nullable=True)
    listing_url: Mapped[str] = mapped_column(Text)
    snippet: Mapped[str] = mapped_column(Text)
    fingerprint: Mapped[str] = mapped_column(Text)
    hydration: Mapped[str] = mapped_column(Text)
    description: Mapped[str | None] = mapped_column(Text, nullable=True)
    first_seen_at: Mapped[str] = mapped_column(Text)
    is_dream: Mapped[int] = mapped_column(Integer, default=0)
    apply_url: Mapped[str | None] = mapped_column(Text, nullable=True)


class HiddenOfferRow(StoreBase):
    """One ``hidden_offers`` marker (quick fix QF-1): an Offer hidden or shown again, why, when."""

    __tablename__ = "hidden_offers"
    __table_args__ = (
        CheckConstraint(HIDDEN_ACTION_CHECK, name="ck_hidden_offers_action"),
        CheckConstraint(HIDDEN_REASON_CHECK, name="ck_hidden_offers_reason"),
    )

    id: Mapped[str] = mapped_column(Text, primary_key=True)
    offer_id: Mapped[str] = mapped_column(Text, ForeignKey("offers.id"))
    action: Mapped[str] = mapped_column(Text)
    reason: Mapped[str] = mapped_column(Text)
    recorded_at: Mapped[str] = mapped_column(Text)


LATEST_ACTION: Final = (
    select(HiddenOfferRow.action)
    .where(HiddenOfferRow.offer_id == OfferRow.id)
    .order_by(HiddenOfferRow.id.desc())
    .limit(1)
    .correlate(OfferRow)
    .scalar_subquery()
)
"""An Offer's latest marker action, ``NULL`` without one; the latest marker wins."""
IS_HIDDEN: Final = func.coalesce(LATEST_ACTION, UNHIDDEN) == HIDDEN
"""Whether an Offer is hidden now (quick fix QF-1)."""
VISIBLE: Final = func.coalesce(LATEST_ACTION, UNHIDDEN) != HIDDEN
"""The ``WHERE`` clause every list query of Offers carries: not hidden now (quick fix QF-1)."""


def _system_clock() -> datetime:
    return datetime.now(UTC)


def to_offer(row: OfferRow, *, hidden: bool = False) -> Offer:
    """Rebuild the stored Offer from ``row``, ``hidden`` as its latest marker says.

    Raises:
        StoreError: The row does not hold a valid Offer. The message names no content.
    """
    try:
        return Offer(
            id=UUID(row.id),
            display_no=row.display_no,
            source=row.source,
            native_id=row.native_id,
            title=row.title,
            company=row.company,
            location=row.location,
            posted_date=None if row.posted_date is None else date.fromisoformat(row.posted_date),
            listing_url=row.listing_url,
            snippet=row.snippet,
            fingerprint=row.fingerprint,
            hydration=row.hydration,  # validated by the model
            description=row.description,
            first_seen_at=row.first_seen_at,
            is_dream=bool(row.is_dream),
            apply_url=row.apply_url,
            is_hidden=hidden,
        )
    except (ValidationError, ValueError) as err:
        raise StoreError(_ROW_INVALID) from err


def _is_hidden(session: Session, offer_id: str) -> bool:
    """Whether the Offer with ``offer_id`` is hidden now."""
    return bool(session.scalar(select(IS_HIDDEN).where(OfferRow.id == offer_id)))


def offer_is_hidden(session: Session, offer_id: str) -> bool:
    """Whether the Offer is hidden now (quick fix QF-1), read in ``session``."""
    return _is_hidden(session, offer_id)


def read_offers(session: Session, *, hidden: bool = False) -> list[Offer]:
    """The visible Offers, or with ``hidden`` the hidden ones, newest ``display_no`` first."""
    statement = (
        select(OfferRow)
        .where(IS_HIDDEN if hidden else VISIBLE)
        .order_by(OfferRow.display_no.desc())
    )
    return [to_offer(row, hidden=hidden) for row in session.scalars(statement)]


def _duplicate(raw: RawOffer, key: str) -> Select[tuple[OfferRow]]:
    """Select a stored Offer with the same source and native id, else the same fingerprint."""
    same_native = (OfferRow.source == raw.source) & (OfferRow.native_id == raw.native_id)
    return (
        select(OfferRow)
        .where(or_(same_native, OfferRow.fingerprint == key))
        .order_by(same_native.desc(), OfferRow.display_no)
        .limit(1)
    )


def _upgrades(found: OfferRow, hydration: Hydration, description: str | None) -> bool:
    """Whether an add of ``hydration`` with ``description`` hydrates the duplicate ``found``."""
    return (
        found.hydration == "snippet_only"
        and hydration in HYDRATED
        and bool((description or "").strip())
    )


def _hydrate_row(
    row: OfferRow, description: str, apply_url: str | None, hydration: Hydration
) -> None:
    """Set ``row``'s text and hydration, and its apply URL when one is given."""
    row.description = description
    row.hydration = hydration
    if apply_url is not None:
        row.apply_url = apply_url


class StoreOffers:
    """Reads and adds Offers, numbered and deduplicated."""

    def __init__(self, sessions: StoreSessions, *, clock: Clock = _system_clock) -> None:
        """Bind the repository to the store's sessions.

        Args:
            sessions: The :class:`StoreSessions` whose unit of work reads and writes.
            clock: Returns the current UTC time, for ``first_seen_at``.
        """
        self._sessions = sessions
        self._clock = clock

    def add(
        self,
        raw: RawOffer,
        *,
        hydration: Hydration,
        description: str | None,
        apply_url: str | None = None,
    ) -> OfferAddOutcome:
        """Store ``raw`` unless it duplicates a stored Offer; see the module docstring.

        Raises:
            StoreUnavailable: The database could not be read or written.
            StoreError: Any other failure; nothing was written.
        """
        key = fingerprint(raw.company, raw.title, raw.location)
        with _ADDING:
            try:
                return self._insert(raw, key, hydration, description, apply_url)
            except IntegrityError:
                existing = self._read_one(_duplicate(raw, key))
                if existing is None:
                    raise StoreError(_CONFLICT_UNRESOLVED) from None
                return OfferAddOutcome(offer=existing, created=False)
            except StoreError:
                raise
            except OperationalError as err:
                raise StoreUnavailable(_WRITE_FAILED) from err
            except SQLAlchemyError as err:
                raise StoreError(_WRITE_FAILED) from err

    def _insert(
        self,
        raw: RawOffer,
        key: str,
        hydration: Hydration,
        description: str | None,
        apply_url: str | None,
    ) -> OfferAddOutcome:
        """Look for a duplicate, else insert at ``max + 1``; one ``BEGIN IMMEDIATE`` unit.

        A ``snippet_only`` duplicate takes a hydrated add's text, in the same unit.
        """
        with self._sessions.unit_of_work(immediate=True) as uow:
            session = uow.session
            found = session.scalars(_duplicate(raw, key)).first()
            if found is not None:
                hidden = _is_hidden(session, found.id)
                if not _upgrades(found, hydration, description):
                    return OfferAddOutcome(offer=to_offer(found, hidden=hidden), created=False)
                _hydrate_row(found, description or "", apply_url, hydration)
                session.flush()
                upgraded = ensure_application(session, found.id)
                offer = to_offer(found, hidden=hidden)
                uow.commit()
                return OfferAddOutcome(
                    offer=offer, created=False, hydrated=True, application_created=upgraded
                )
            row = self._row(session, raw, key, hydration, description)
            session.add(row)
            session.flush()
            applied = hydration in HYDRATED and ensure_application(session, row.id)
            offer = to_offer(row)
            uow.commit()
            return OfferAddOutcome(offer=offer, created=True, application_created=applied)

    def _row(
        self,
        session: Session,
        raw: RawOffer,
        key: str,
        hydration: Hydration,
        description: str | None,
    ) -> OfferRow:
        highest = session.scalar(select(func.max(OfferRow.display_no)))
        return OfferRow(
            id=str(uuid7()),
            display_no=(0 if highest is None else int(highest)) + 1,
            source=raw.source,
            native_id=raw.native_id,
            title=raw.title,
            company=raw.company,
            location=raw.location,
            posted_date=None if raw.posted_date is None else raw.posted_date.isoformat(),
            listing_url=raw.listing_url,
            snippet=raw.snippet,
            fingerprint=key,
            hydration=hydration,
            description=description,
            first_seen_at=format_timestamp(self._clock()),
            is_dream=0,
        )

    def get(self, offer_id: UUID) -> Offer | None:
        """The Offer with ``offer_id``, hidden or not, or ``None``."""
        return self._read_one(select(OfferRow).where(OfferRow.id == str(offer_id)))

    def get_by_display_no(self, display_no: int) -> Offer | None:
        """The Offer numbered ``display_no``, hidden or not, or ``None``."""
        return self._read_one(select(OfferRow).where(OfferRow.display_no == display_no))

    def list(self) -> list[Offer]:
        """Every Offer not hidden (quick fix QF-1), newest ``display_no`` first."""
        try:
            with self._sessions.unit_of_work() as uow:
                return read_offers(uow.session)
        except StoreError:
            raise
        except OperationalError as err:
            raise StoreUnavailable(_READ_FAILED) from err
        except SQLAlchemyError as err:
            raise StoreError(_READ_FAILED) from err

    def set_dream(self, offer_id: UUID, is_dream: bool) -> tuple[Offer, bool] | None:
        """Set the dream flag of the Offer with ``offer_id``.

        Returns:
            The Offer as now stored and whether the flag changed; ``None`` when no Offer has
            ``offer_id``, and nothing was written.

        Raises:
            StoreUnavailable: The database could not be read or written.
            StoreError: Any other failure; nothing was written.
        """
        try:
            with self._sessions.unit_of_work(immediate=True) as uow:
                row = uow.session.get(OfferRow, str(offer_id))
                if row is None:
                    return None
                wanted = int(is_dream)
                changed = row.is_dream != wanted
                if changed:
                    row.is_dream = wanted
                    uow.session.flush()
                offer = to_offer(row, hidden=_is_hidden(uow.session, row.id))
                uow.commit()
                return offer, changed
        except StoreError:
            raise
        except OperationalError as err:
            raise StoreUnavailable(_WRITE_FAILED) from err
        except SQLAlchemyError as err:
            raise StoreError(_WRITE_FAILED) from err

    def hydrate(
        self,
        offer_id: UUID,
        *,
        description: str,
        apply_url: str | None,
        hydration: Hydration,
        expected: Hydration | None = None,
    ) -> OfferHydration | None:
        """Set the text of the Offer with ``offer_id``; one ``BEGIN IMMEDIATE`` unit of work.

        The apply URL is replaced only when one is given. The first hydration creates the
        Offer's Application in the same unit. With ``expected``, it is a compare-and-set: the
        stored hydration is checked inside the unit (story 9.3).

        Returns:
            The Offer as now stored, its previous hydration and whether its Application was
            created; ``None`` when no Offer has ``offer_id``, or its hydration is not
            ``expected``, and nothing was written.

        Raises:
            StoreUnavailable: The database could not be read or written.
            StoreError: Any other failure; nothing was written.
        """
        try:
            with self._sessions.unit_of_work(immediate=True) as uow:
                row = uow.session.get(OfferRow, str(offer_id))
                if row is None or (expected is not None and row.hydration != expected):
                    return None
                previous = to_offer(row).hydration
                _hydrate_row(row, description, apply_url, hydration)
                uow.session.flush()
                applied = ensure_application(uow.session, row.id)
                offer = to_offer(row, hidden=_is_hidden(uow.session, row.id))
                uow.commit()
                return OfferHydration(offer=offer, previous=previous, application_created=applied)
        except StoreError:
            raise
        except OperationalError as err:
            raise StoreUnavailable(_WRITE_FAILED) from err
        except SQLAlchemyError as err:
            raise StoreError(_WRITE_FAILED) from err

    def revert_hydration(self, offer_id: UUID, *, description: str) -> Offer | None:
        """Make a ``driven`` Offer holding ``description`` ``snippet_only`` again (story 9.3).

        Its description and apply URL are cleared in one ``BEGIN IMMEDIATE`` unit of work; its
        Application is kept. See the port.

        Raises:
            StoreUnavailable: The database could not be read or written.
            StoreError: Any other failure; nothing was written.
        """
        try:
            with self._sessions.unit_of_work(immediate=True) as uow:
                row = uow.session.get(OfferRow, str(offer_id))
                if row is None or row.hydration != "driven" or row.description != description:
                    return None
                row.hydration = "snippet_only"
                row.description = None
                row.apply_url = None
                uow.session.flush()
                offer = to_offer(row, hidden=_is_hidden(uow.session, row.id))
                uow.commit()
                return offer
        except StoreError:
            raise
        except OperationalError as err:
            raise StoreUnavailable(_WRITE_FAILED) from err
        except SQLAlchemyError as err:
            raise StoreError(_WRITE_FAILED) from err

    def _read_one(self, query: Select[tuple[OfferRow]]) -> Offer | None:
        statement = query.add_columns(IS_HIDDEN).limit(1)
        try:
            with self._sessions.unit_of_work() as uow:
                found = uow.session.execute(statement).first()
                return None if found is None else to_offer(found[0], hidden=bool(found[1]))
        except StoreError:
            raise
        except OperationalError as err:
            raise StoreUnavailable(_READ_FAILED) from err
        except SQLAlchemyError as err:
            raise StoreError(_READ_FAILED) from err


# mypy --strict checks here that the store satisfies the port.
_OFFERS_PORT: Final[type[OfferRepository]] = StoreOffers
_REVERTER_PORT: Final[type[HydrationReverter]] = StoreOffers
