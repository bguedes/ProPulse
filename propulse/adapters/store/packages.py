"""The package snapshots store: ``package_snapshots`` (story 3.10A).

:class:`StorePackageSnapshots` implements
:class:`propulse.ports.packages.PackageSnapshotRepository` on the domain unit of work. Rows are
append-only (migration ``0021`` triggers), one per Application and version; the CV, the answers
and the field list are JSON. An Application's latest row is its highest version.

:meth:`StorePackageSnapshots.add` inserts the row in a ``BEGIN IMMEDIATE`` unit of work, so two
copies at once cannot both write a version: the second waits, then its insert is refused. It
flushes the row, calls ``before_commit`` (the version's files take their names there) and only
then commits; any failure rolls the row back. A version the Application already holds is
refused with :class:`~propulse.ports.errors.PackageVersionTaken`, so the caller can re-read the
latest and retry. :meth:`StorePackageSnapshots.latest_for_offer` reads the versions of the
Offer's own Application only.
"""

from collections.abc import Callable
from datetime import UTC, datetime
from typing import Final
from uuid import UUID

from pydantic import TypeAdapter, ValidationError
from sqlalchemy import ForeignKey, Integer, Select, Text, select
from sqlalchemy.exc import OperationalError, SQLAlchemyError
from sqlalchemy.orm import Mapped, mapped_column

from propulse.adapters.store.append_only import PACKAGE_SNAPSHOTS_REPLACE_REJECTED
from propulse.adapters.store.applications import ApplicationRow
from propulse.adapters.store.audit_log import StoreBase
from propulse.adapters.store.sessions import StoreSessions
from propulse.domain.ats import AtsTarget
from propulse.domain.cv import CvDocument
from propulse.domain.ids import uuid7
from propulse.domain.packages import NewPackageSnapshot, PackageAnswer, PackageSnapshot
from propulse.observability import format_timestamp
from propulse.ports.errors import (
    PackageSnapshotsAppendOnlyViolation,
    PackageVersionTaken,
    StoreError,
    StoreUnavailable,
)
from propulse.ports.packages import PackageSnapshotRepository, nothing

type Clock = Callable[[], datetime]

_READ_FAILED: Final = "the store failed to read the package snapshots"
_WRITE_FAILED: Final = "the store failed to write the package snapshot"
_ROW_INVALID: Final = "a package_snapshots row could not be read back"
_VERSION_TAKEN: Final = "another copy froze this package version first"
_ANSWERS: Final = TypeAdapter(tuple[PackageAnswer, ...])


class PackageSnapshotRow(StoreBase):
    """One ``package_snapshots`` row."""

    __tablename__ = "package_snapshots"

    id: Mapped[str] = mapped_column(Text, primary_key=True)
    application_id: Mapped[str] = mapped_column(Text, ForeignKey("applications.id"))
    offer_id: Mapped[str] = mapped_column(Text, ForeignKey("offers.id"))
    package_version: Mapped[int] = mapped_column(Integer)
    created_at: Mapped[str] = mapped_column(Text)
    adaptation_run_key: Mapped[str] = mapped_column(Text)
    answers_run_key: Mapped[str | None] = mapped_column(Text, nullable=True)
    target_language: Mapped[str] = mapped_column(Text)
    cv_document: Mapped[str] = mapped_column(Text)
    answers: Mapped[str] = mapped_column(Text)
    field_list: Mapped[str] = mapped_column(Text)
    block: Mapped[str] = mapped_column(Text)
    docx_host_path: Mapped[str] = mapped_column(Text)
    docx_hash: Mapped[str] = mapped_column(Text)
    pdf_host_path: Mapped[str] = mapped_column(Text)
    pdf_hash: Mapped[str] = mapped_column(Text)


def _system_clock() -> datetime:
    return datetime.now(UTC)


def to_snapshot(row: PackageSnapshotRow) -> PackageSnapshot:
    """Rebuild the stored snapshot from ``row``.

    Raises:
        StoreError: The row does not hold a valid snapshot. The message names no content.
    """
    try:
        return PackageSnapshot(
            application_id=UUID(row.application_id),
            offer_id=UUID(row.offer_id),
            package_version=row.package_version,
            created_at=row.created_at,
            adaptation_run_key=row.adaptation_run_key,
            answers_run_key=row.answers_run_key,
            target_language=row.target_language,  # validated by the model
            cv_document=CvDocument.model_validate_json(row.cv_document),
            answers=_ANSWERS.validate_json(row.answers),
            field_list=AtsTarget.model_validate_json(row.field_list),
            block=row.block,
            docx_host_path=row.docx_host_path,
            docx_hash=row.docx_hash,
            pdf_host_path=row.pdf_host_path,
            pdf_hash=row.pdf_hash,
        )
    except (ValidationError, ValueError) as err:
        raise StoreError(_ROW_INVALID) from err


def _row(snapshot: NewPackageSnapshot, created_at: str) -> PackageSnapshotRow:
    return PackageSnapshotRow(
        id=str(uuid7()),
        application_id=str(snapshot.application_id),
        offer_id=str(snapshot.offer_id),
        package_version=snapshot.package_version,
        created_at=created_at,
        adaptation_run_key=snapshot.adaptation_run_key,
        answers_run_key=snapshot.answers_run_key,
        target_language=snapshot.target_language,
        cv_document=snapshot.cv_document.model_dump_json(),
        answers=_ANSWERS.dump_json(snapshot.answers).decode("utf-8"),
        field_list=snapshot.field_list.model_dump_json(),
        block=snapshot.block,
        docx_host_path=snapshot.docx_host_path,
        docx_hash=snapshot.docx_hash,
        pdf_host_path=snapshot.pdf_host_path,
        pdf_hash=snapshot.pdf_hash,
    )


class StorePackageSnapshots:
    """Appends frozen packages and reads each Application's latest."""

    def __init__(self, sessions: StoreSessions, *, clock: Clock = _system_clock) -> None:
        """Bind the repository to the store's sessions.

        Args:
            sessions: The :class:`StoreSessions` whose unit of work reads and writes.
            clock: Returns the current UTC time, for ``created_at``.
        """
        self._sessions = sessions
        self._clock = clock

    def add(
        self, snapshot: NewPackageSnapshot, *, before_commit: Callable[[], None] = nothing
    ) -> PackageSnapshot:
        """Append ``snapshot``, dated now; ``before_commit`` runs between the insert and commit.

        Raises:
            PackageVersionTaken: The Application already holds this version; nothing was
                written, and ``before_commit`` was not called.
            StoreUnavailable: The database could not be written.
            StoreError: Any other failure; nothing was written, and ``before_commit`` was not
                called.
            Exception: Whatever ``before_commit`` raised; the row was rolled back.
        """
        row = _row(snapshot, format_timestamp(self._clock()))
        try:
            with self._sessions.unit_of_work(immediate=True) as uow:
                uow.session.add(row)
                uow.session.flush()
                stored = to_snapshot(row)
                before_commit()
                uow.commit()
                return stored
        except PackageSnapshotsAppendOnlyViolation as err:
            if str(err) == PACKAGE_SNAPSHOTS_REPLACE_REJECTED:
                raise PackageVersionTaken(_VERSION_TAKEN) from err
            raise
        except StoreError:
            raise
        except OperationalError as err:
            raise StoreUnavailable(_WRITE_FAILED) from err
        except SQLAlchemyError as err:
            raise StoreError(_WRITE_FAILED) from err

    def latest(self, application_id: UUID) -> PackageSnapshot | None:
        """The Application's highest version, or ``None``."""
        return self._latest(
            select(PackageSnapshotRow).where(
                PackageSnapshotRow.application_id == str(application_id)
            )
        )

    def latest_for_offer(self, offer_id: UUID) -> PackageSnapshot | None:
        """The highest version of the Offer's current Application, or ``None``."""
        application = (
            select(ApplicationRow.id)
            .where(ApplicationRow.offer_id == str(offer_id))
            .scalar_subquery()
        )
        return self._latest(
            select(PackageSnapshotRow).where(
                PackageSnapshotRow.offer_id == str(offer_id),
                PackageSnapshotRow.application_id == application,
            )
        )

    def _latest(self, statement: Select[tuple[PackageSnapshotRow]]) -> PackageSnapshot | None:
        newest = statement.order_by(PackageSnapshotRow.package_version.desc()).limit(1)
        try:
            with self._sessions.unit_of_work() as uow:
                row = uow.session.scalars(newest).first()
                return None if row is None else to_snapshot(row)
        except StoreError:
            raise
        except OperationalError as err:
            raise StoreUnavailable(_READ_FAILED) from err
        except SQLAlchemyError as err:
            raise StoreError(_READ_FAILED) from err


# mypy --strict checks here that the store satisfies the port.
_SNAPSHOTS_PORT: Final[type[PackageSnapshotRepository]] = StorePackageSnapshots
