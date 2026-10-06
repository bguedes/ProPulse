"""The pre-fill outcomes (story 6.5): ``prefills``, append-only.

:class:`StorePrefills` implements :class:`propulse.ports.prefills.PrefillRepository`:
:meth:`~StorePrefills.add` appends one row per pre-fill, against the Application and the package
version it typed from; :meth:`~StorePrefills.latest` answers the Application's highest id. A row
is never changed nor deleted (migration ``0035``'s triggers), and it holds no typed value.

Story 6.6: :meth:`~StorePrefills.acknowledge` appends a marker row (``status`` is
:data:`ACKNOWLEDGED_STATUS`, ``outcome`` names only when) once Bruno says he checked the
employer's site after a ``page_acted`` pre-fill. :meth:`~StorePrefills.latest` skips marker
rows, and :meth:`~StorePrefills.acknowledged` answers whether the Application's latest row,
drafting records aside, is one (no pre-fill since).

Story 9.5: :meth:`~StorePrefills.record_drafting` appends a press's drafting stop (``status``
is :data:`DRAFTING_STATUS`, ``package_version`` 0: nothing was frozen; ``outcome`` holds the
answers-only job's id, the read's ``observed_at`` and when), read back by
:meth:`~StorePrefills.latest_drafting`. No migration: the columns are 6.5's.

Story 9.6: :meth:`~StorePrefills.record_sent` appends what happened to a fill's ``Tu l'as
envoyée ?`` question (``status`` :data:`SENT_SHOWN_STATUS` or :data:`SENT_NOT_YET_STATUS`,
``package_version`` the version that fill typed, ``outcome`` the
:class:`~propulse.domain.sent_question.SentRecord`), read back by
:meth:`~StorePrefills.sent_records`; :meth:`~StorePrefills.latest_handed_over` answers the
latest outcome that handed a window over, which the question is about. Neither record is a
pre-fill nor an acknowledgement: :meth:`~StorePrefills.latest` and
:meth:`~StorePrefills.acknowledged` skip them, like drafting records. No migration.
"""

import json
from typing import Final
from uuid import UUID

from pydantic import ValidationError
from sqlalchemy import ForeignKey, Integer, Text, or_, select
from sqlalchemy.exc import OperationalError, SQLAlchemyError
from sqlalchemy.orm import Mapped, mapped_column

from propulse.adapters.store.audit_log import StoreBase
from propulse.adapters.store.sessions import StoreSessions
from propulse.domain.ids import uuid7
from propulse.domain.prefill import DERIVED_FIELDS, PrefillOutcome
from propulse.domain.prefill_press import DraftingRecord
from propulse.domain.sent_question import (
    HANDED_OVER_STATUSES,
    SentEvent,
    SentRecord,
    handed_over,
)
from propulse.ports.errors import StoreError, StoreUnavailable
from propulse.ports.prefills import PrefillRepository, SentRecordRepository

_READ_FAILED: Final = "the store failed to read the pre-fill outcomes"
_WRITE_FAILED: Final = "the store failed to write a pre-fill outcome"
_ROW_INVALID: Final = "a prefills row could not be read back"
ACKNOWLEDGED_STATUS: Final = "site_checked"
"""The ``status`` of a marker row: Bruno checked the employer's site after ``page_acted``."""
DRAFTING_STATUS: Final = "drafting"
"""The ``status`` of a press's drafting record (story 9.5); nothing was frozen or filled."""
SENT_SHOWN_STATUS: Final = "sent_shown"
"""The ``status`` of a record that the Brief showed ``Tu l'as envoyée ?`` (story 9.6)."""
SENT_NOT_YET_STATUS: Final = "sent_not_yet"
"""The ``status`` of Bruno's ``Pas encore`` to that question (story 9.6)."""
SENT_STATUSES: Final = {SentEvent.SHOWN: SENT_SHOWN_STATUS, SentEvent.NOT_YET: SENT_NOT_YET_STATUS}
ASIDE: Final = (DRAFTING_STATUS, SENT_SHOWN_STATUS, SENT_NOT_YET_STATUS)
"""The records that are neither a pre-fill nor an acknowledgement."""
MARKERS: Final = (ACKNOWLEDGED_STATUS, *ASIDE)
HANDED_OVER_SCAN: Final = 50
"""How many of the latest ``ok`` or ``page_acted`` rows are looked at for one with a reference:
rows stored before story 9.6 carry none."""


class PrefillRow(StoreBase):
    """One ``prefills`` row: one pre-fill of one Application's form (story 6.5), or a marker."""

    __tablename__ = "prefills"

    id: Mapped[str] = mapped_column(Text, primary_key=True)
    application_id: Mapped[str] = mapped_column(Text, ForeignKey("applications.id"))
    offer_id: Mapped[str] = mapped_column(Text, ForeignKey("offers.id"))
    package_version: Mapped[int] = mapped_column(Integer)
    status: Mapped[str | None] = mapped_column(Text, nullable=True)
    outcome: Mapped[str] = mapped_column(Text)
    created_at: Mapped[str] = mapped_column(Text)


class StorePrefills:
    """Appends and reads the pre-fill outcomes and their acknowledgements."""

    def __init__(self, sessions: StoreSessions) -> None:
        """Bind the repository to the store's sessions.

        Args:
            sessions: The store's sessions.
        """
        self._sessions = sessions

    def add(self, outcome: PrefillOutcome, *, offer_id: UUID) -> None:
        """Append ``outcome``; see the port."""
        self._append(
            PrefillRow(
                id=str(uuid7()),
                application_id=str(outcome.application_id),
                offer_id=str(offer_id),
                package_version=outcome.package_version,
                status=None if outcome.status is None else outcome.status.value,
                outcome=outcome.model_dump_json(exclude=set(DERIVED_FIELDS)),
                created_at=outcome.at,
            )
        )

    def acknowledge(
        self, application_id: UUID, *, offer_id: UUID, package_version: int, at: str
    ) -> None:
        """Append an acknowledgement marker; see the port."""
        self._append(
            PrefillRow(
                id=str(uuid7()),
                application_id=str(application_id),
                offer_id=str(offer_id),
                package_version=package_version,
                status=ACKNOWLEDGED_STATUS,
                outcome=json.dumps({"acknowledged_at": at}),
                created_at=at,
            )
        )

    def record_drafting(
        self, application_id: UUID, *, offer_id: UUID, record: DraftingRecord
    ) -> None:
        """Append a press's drafting record; see the port."""
        self._append(
            PrefillRow(
                id=str(uuid7()),
                application_id=str(application_id),
                offer_id=str(offer_id),
                package_version=0,
                status=DRAFTING_STATUS,
                outcome=record.model_dump_json(),
                created_at=record.at,
            )
        )

    def latest_drafting(self, application_id: UUID) -> DraftingRecord | None:
        """The Application's latest drafting record; see the port."""
        statement = (
            select(PrefillRow.outcome)
            .where(
                PrefillRow.application_id == str(application_id),
                PrefillRow.status == DRAFTING_STATUS,
            )
            .order_by(PrefillRow.id.desc())
            .limit(1)
        )
        try:
            with self._sessions.unit_of_work() as uow:
                stored = uow.session.scalars(statement).first()
            return None if stored is None else DraftingRecord.model_validate_json(stored)
        except ValidationError as err:
            raise StoreError(_ROW_INVALID) from err
        except OperationalError as err:
            raise StoreUnavailable(_READ_FAILED) from err
        except SQLAlchemyError as err:
            raise StoreError(_READ_FAILED) from err

    def record_sent(
        self, application_id: UUID, *, offer_id: UUID, package_version: int, record: SentRecord
    ) -> None:
        """Append what happened to a fill's question; see the port."""
        self._append(
            PrefillRow(
                id=str(uuid7()),
                application_id=str(application_id),
                offer_id=str(offer_id),
                package_version=package_version,
                status=SENT_STATUSES[record.event],
                outcome=record.model_dump_json(),
                created_at=record.at,
            )
        )

    def sent_records(self, application_id: UUID, fill_ref: str) -> tuple[SentRecord, ...]:
        """What was recorded about the question of the fill ``fill_ref``; see the port."""
        statement = (
            select(PrefillRow.outcome)
            .where(
                PrefillRow.application_id == str(application_id),
                PrefillRow.status.in_(tuple(SENT_STATUSES.values())),
            )
            .order_by(PrefillRow.id)
        )
        try:
            with self._sessions.unit_of_work() as uow:
                stored = list(uow.session.scalars(statement))
            records = tuple(SentRecord.model_validate_json(item) for item in stored)
        except ValidationError as err:
            raise StoreError(_ROW_INVALID) from err
        except OperationalError as err:
            raise StoreUnavailable(_READ_FAILED) from err
        except SQLAlchemyError as err:
            raise StoreError(_READ_FAILED) from err
        return tuple(record for record in records if record.fill_ref == fill_ref)

    def latest_handed_over(self, application_id: UUID) -> PrefillOutcome | None:
        """The Application's latest outcome that handed a window over; see the port."""
        statement = (
            select(PrefillRow.outcome)
            .where(
                PrefillRow.application_id == str(application_id),
                PrefillRow.status.in_(tuple(status.value for status in HANDED_OVER_STATUSES)),
            )
            .order_by(PrefillRow.id.desc())
            .limit(HANDED_OVER_SCAN)
        )
        try:
            with self._sessions.unit_of_work() as uow:
                stored = list(uow.session.scalars(statement))
            for item in stored:
                outcome = PrefillOutcome.model_validate_json(item)
                if handed_over(outcome):
                    return outcome
        except ValidationError as err:
            raise StoreError(_ROW_INVALID) from err
        except OperationalError as err:
            raise StoreUnavailable(_READ_FAILED) from err
        except SQLAlchemyError as err:
            raise StoreError(_READ_FAILED) from err
        return None

    def latest(self, application_id: UUID) -> PrefillOutcome | None:
        """The Application's latest outcome, markers aside; see the port."""
        statement = (
            select(PrefillRow.outcome)
            .where(
                PrefillRow.application_id == str(application_id),
                or_(PrefillRow.status.is_(None), PrefillRow.status.not_in(MARKERS)),
            )
            .order_by(PrefillRow.id.desc())
            .limit(1)
        )
        try:
            with self._sessions.unit_of_work() as uow:
                stored = uow.session.scalars(statement).first()
            return None if stored is None else PrefillOutcome.model_validate_json(stored)
        except ValidationError as err:
            raise StoreError(_ROW_INVALID) from err
        except OperationalError as err:
            raise StoreUnavailable(_READ_FAILED) from err
        except SQLAlchemyError as err:
            raise StoreError(_READ_FAILED) from err

    def acknowledged(self, application_id: UUID) -> bool:
        """Whether the latest row, drafting and question records aside, is a marker."""
        statement = (
            select(PrefillRow.status)
            .where(
                PrefillRow.application_id == str(application_id),
                or_(PrefillRow.status.is_(None), PrefillRow.status.not_in(ASIDE)),
            )
            .order_by(PrefillRow.id.desc())
            .limit(1)
        )
        try:
            with self._sessions.unit_of_work() as uow:
                status = uow.session.scalars(statement).first()
        except OperationalError as err:
            raise StoreUnavailable(_READ_FAILED) from err
        except SQLAlchemyError as err:
            raise StoreError(_READ_FAILED) from err
        return status == ACKNOWLEDGED_STATUS

    def _append(self, row: PrefillRow) -> None:
        try:
            with self._sessions.unit_of_work(immediate=True) as uow:
                uow.session.add(row)
                uow.session.flush()
                uow.commit()
        except StoreError:
            raise
        except OperationalError as err:
            raise StoreUnavailable(_WRITE_FAILED) from err
        except SQLAlchemyError as err:
            raise StoreError(_WRITE_FAILED) from err


# mypy --strict checks here that the store satisfies the port.
_PREFILL_PORT: Final[type[PrefillRepository]] = StorePrefills
_SENT_PORT: Final[type[SentRecordRepository]] = StorePrefills
