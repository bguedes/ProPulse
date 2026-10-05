"""Hidden Offers (quick fix QF-1): the one-time chrome sweep, the hidden list, and unhiding.

:func:`sweep_digest_chrome` runs once per store. It reads, without the write lock, whether the
``settings`` key :data:`~propulse.domain.hidden.CHROME_SWEEP_KEY` exists (then it does nothing,
ever again) and every visible Offer's title, company, origin and protections. An Offer is
hidden only when its title **and** company are both digest chrome, it was collected from a
digest (never ``manual``), it is still ``snippet_only``, and it has no Application, no
adaptation and no package. An Offer with one chrome field, or both but protected, is a suspect:
left visible and named so Bruno can look at it. Only when there is something to hide is a
``BEGIN IMMEDIATE`` unit taken, which writes the markers and the key together; otherwise the
key alone is written. No Offer row is deleted nor changed.

:class:`StoreHiddenOffers` implements :class:`propulse.ports.offers.HiddenOfferRepository`:
the hidden list, their count, and :meth:`StoreHiddenOffers.unhide`, which appends an
``unhidden`` marker; the latest marker wins.
"""

import json
from collections.abc import Callable, Sequence
from datetime import UTC, datetime
from typing import Final
from uuid import UUID

from sqlalchemy import Row, exists, func, or_, select
from sqlalchemy.exc import OperationalError, SQLAlchemyError
from sqlalchemy.orm import Session

from propulse.adapters.store.adaptations import AdaptationRow
from propulse.adapters.store.applications import ApplicationRow
from propulse.adapters.store.offers import (
    IS_HIDDEN,
    VISIBLE,
    HiddenOfferRow,
    OfferRow,
    read_offers,
)
from propulse.adapters.store.packages import PackageSnapshotRow
from propulse.adapters.store.sessions import StoreSessions
from propulse.adapters.store.settings import SettingRow
from propulse.domain.digest_chrome import ChromeMatch, chrome_match
from propulse.domain.hidden import (
    CHROME_SWEEP_KEY,
    DIGEST_CHROME,
    HIDDEN,
    UNHIDDEN,
    ChromeSweep,
    HiddenAction,
    HiddenOffer,
    NumberedOffer,
)
from propulse.domain.ids import uuid7
from propulse.domain.offers import MANUAL_SOURCE, Offer
from propulse.observability import format_timestamp
from propulse.ports.errors import StoreError, StoreUnavailable
from propulse.ports.offers import HiddenOfferRepository

type Clock = Callable[[], datetime]

SNIPPET_ONLY: Final = "snippet_only"
_SWEEP_FAILED: Final = "the store failed to sweep the digest chrome Offers"
_READ_FAILED: Final = "the store failed to read the hidden Offers"
_WRITE_FAILED: Final = "the store failed to show the Offer again"
_ROW_INVALID: Final = "an offers row could not be read back"


def _system_clock() -> datetime:
    return datetime.now(UTC)


_PROTECTED: Final = or_(
    exists().where(ApplicationRow.offer_id == OfferRow.id),
    exists().where(AdaptationRow.offer_id == OfferRow.id),
    exists().where(PackageSnapshotRow.offer_id == OfferRow.id),
)
_CANDIDATES: Final = (
    select(
        OfferRow.id,
        OfferRow.display_no,
        OfferRow.title,
        OfferRow.company,
        OfferRow.source,
        OfferRow.hydration,
        _PROTECTED,
    )
    .where(VISIBLE)
    .order_by(OfferRow.display_no)
)

type _Candidate = Row[tuple[str, int, str, str, str, str, bool]]


def _hideable(row: _Candidate) -> bool:
    """Collected from a digest, still a snippet, and nothing done with it."""
    return row[4] != MANUAL_SOURCE and row[5] == SNIPPET_ONLY and not row[6]


def _classify(rows: Sequence[_Candidate]) -> ChromeSweep:
    """The Offers to hide and the suspects to name, in stored order."""
    hidden: list[HiddenOffer] = []
    suspects: list[NumberedOffer] = []
    for row in rows:
        match = chrome_match(row[2], row[3])
        if match is ChromeMatch.NONE:
            continue
        named = NumberedOffer(UUID(row[0]), int(row[1]))
        (hidden if match is ChromeMatch.FULL and _hideable(row) else suspects).append(named)
    return ChromeSweep(hidden=tuple(hidden), suspects=tuple(suspects))


def _marker(offer_id: str, action: HiddenAction, at: str) -> HiddenOfferRow:
    return HiddenOfferRow(
        id=str(uuid7()), offer_id=offer_id, action=action, reason=DIGEST_CHROME, recorded_at=at
    )


def _done(sweep: ChromeSweep, at: str) -> SettingRow:
    value = {"hidden": len(sweep.hidden), "suspects": len(sweep.suspects)}
    return SettingRow(key=CHROME_SWEEP_KEY, value=json.dumps(value, sort_keys=True), updated_at=at)


def _swept(session: Session) -> bool:
    return session.get(SettingRow, CHROME_SWEEP_KEY) is not None


def sweep_digest_chrome(
    sessions: StoreSessions, *, clock: Clock = _system_clock
) -> ChromeSweep | None:
    """Hide the stored chrome Offers once, and name the suspects; see the module docstring.

    Args:
        sessions: The store's sessions.
        clock: Returns the current UTC time, for the markers and the key.

    Returns:
        What this sweep did; ``None`` when a sweep already ran, and nothing was written.

    Raises:
        StoreUnavailable: The database could not be read or written.
        StoreError: Any other failure; nothing was written.
    """
    try:
        with sessions.unit_of_work() as uow:
            if _swept(uow.session):
                return None
            found = _classify(uow.session.execute(_CANDIDATES).all())
        at = format_timestamp(clock())
        with sessions.unit_of_work(immediate=bool(found.hidden)) as uow:
            session = uow.session
            if _swept(session):  # another sweep finished in between
                return None
            if found.hidden:
                wanted = [str(item.offer_id) for item in found.hidden]
                still = set(
                    session.scalars(select(OfferRow.id).where(OfferRow.id.in_(wanted), VISIBLE))
                )
                kept = tuple(item for item in found.hidden if str(item.offer_id) in still)
                found = ChromeSweep(hidden=kept, suspects=found.suspects)
                session.add_all(_marker(str(item.offer_id), HIDDEN, at) for item in kept)
            session.add(_done(found, at))
            session.flush()
            uow.commit()
            return found
    except StoreError:
        raise
    except ValueError as err:
        raise StoreError(_ROW_INVALID) from err
    except OperationalError as err:
        raise StoreUnavailable(_SWEEP_FAILED) from err
    except SQLAlchemyError as err:
        raise StoreError(_SWEEP_FAILED) from err


class StoreHiddenOffers:
    """Lists the hidden Offers, counts them, and shows one again."""

    def __init__(self, sessions: StoreSessions, *, clock: Clock = _system_clock) -> None:
        """Bind the repository to the store's sessions.

        Args:
            sessions: The store's sessions.
            clock: Returns the current UTC time, for an ``unhidden`` marker.
        """
        self._sessions = sessions
        self._clock = clock

    def hidden(self) -> list[Offer]:
        """Every hidden Offer, newest ``display_no`` first."""
        try:
            with self._sessions.unit_of_work() as uow:
                return read_offers(uow.session, hidden=True)
        except StoreError:
            raise
        except OperationalError as err:
            raise StoreUnavailable(_READ_FAILED) from err
        except SQLAlchemyError as err:
            raise StoreError(_READ_FAILED) from err

    def chrome_hidden_count(self) -> int:
        """How many Offers are hidden now; digest chrome is the only reason today."""
        statement = select(func.count()).select_from(OfferRow).where(IS_HIDDEN)
        try:
            with self._sessions.unit_of_work() as uow:
                return int(uow.session.scalar(statement) or 0)
        except OperationalError as err:
            raise StoreUnavailable(_READ_FAILED) from err
        except SQLAlchemyError as err:
            raise StoreError(_READ_FAILED) from err

    def unhide(self, offer_id: UUID) -> bool:
        """Append an ``unhidden`` marker when the Offer is hidden; say whether it was."""
        wanted = str(offer_id)
        try:
            with self._sessions.unit_of_work(immediate=True) as uow:
                hidden = uow.session.scalar(select(IS_HIDDEN).where(OfferRow.id == wanted))
                if not hidden:
                    return False
                at = format_timestamp(self._clock())
                uow.session.add(_marker(wanted, UNHIDDEN, at))
                uow.session.flush()
                uow.commit()
                return True
        except StoreError:
            raise
        except OperationalError as err:
            raise StoreUnavailable(_WRITE_FAILED) from err
        except SQLAlchemyError as err:
            raise StoreError(_WRITE_FAILED) from err


# mypy --strict checks here that the store satisfies the port.
_HIDDEN_PORT: Final[type[HiddenOfferRepository]] = StoreHiddenOffers
