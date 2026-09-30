"""The versioned inputs store: ``input_versions`` and ``claim_requirements`` (story 1.8).

:class:`StoreInputs` implements :class:`propulse.ports.inputs.InputsRepository` on the domain
unit of work. Versions are append-only (migration ``0004`` triggers); the next number is read
and the row inserted in one transaction, and a confirm whose source hash equals the current
version's adds nothing. The ``required`` flags are keyed by claim fingerprint. A version's claim
set is derived from its CV on every read.
"""

from collections.abc import Callable
from datetime import UTC, datetime
from typing import Final

from pydantic import TypeAdapter, ValidationError
from sqlalchemy import Boolean, Integer, Select, Text, func, select
from sqlalchemy.dialects.sqlite import insert as sqlite_insert
from sqlalchemy.exc import OperationalError, SQLAlchemyError
from sqlalchemy.orm import Mapped, mapped_column

from propulse.adapters.store.audit_log import StoreBase
from propulse.adapters.store.sessions import StoreSessions
from propulse.domain.claims import derive_claims
from propulse.domain.cv import CvDocument
from propulse.domain.ids import uuid7
from propulse.domain.inputs import AddOutcome, InputVersion, NewInputVersion
from propulse.domain.profile import Profile
from propulse.observability import format_timestamp
from propulse.ports.errors import StoreError, StoreUnavailable
from propulse.ports.inputs import InputsRepository

type Clock = Callable[[], datetime]

_READ_FAILED: Final = "the store failed to read the imported CV"
_WRITE_FAILED: Final = "the store failed to write the imported CV"
_ROW_INVALID: Final = "an input_versions row could not be read back"


class InputVersionRow(StoreBase):
    """One ``input_versions`` row; the documents are JSON text."""

    __tablename__ = "input_versions"

    id: Mapped[str] = mapped_column(Text, primary_key=True)
    version: Mapped[int] = mapped_column(Integer, unique=True)
    imported_at: Mapped[str] = mapped_column(Text)
    source_hash: Mapped[str] = mapped_column(Text)
    cv_document: Mapped[str] = mapped_column(Text)
    claim_set: Mapped[str] = mapped_column(Text)
    profile: Mapped[str] = mapped_column(Text)
    voice_samples: Mapped[str] = mapped_column(Text)


class ClaimRequirementRow(StoreBase):
    """One ``claim_requirements`` row: Bruno's flag on one claim fingerprint."""

    __tablename__ = "claim_requirements"

    fingerprint: Mapped[str] = mapped_column(Text, primary_key=True)
    required: Mapped[bool] = mapped_column(Boolean)
    updated_at: Mapped[str] = mapped_column(Text)


def _system_clock() -> datetime:
    return datetime.now(UTC)


_VOICE: Final = TypeAdapter(tuple[str, ...])
"""``voice_samples`` is a JSON list of texts, verbatim."""


def to_version(row: InputVersionRow) -> InputVersion:
    """Rebuild the stored version from ``row``.

    The claim set is derived again from the stored CV rather than read from ``claim_set``, so
    a version imported before a claim kind existed gets it too (story 3.4); the column is still
    written.

    Raises:
        StoreError: The row does not hold a valid version. The message names no content.
    """
    try:
        cv_document = CvDocument.model_validate_json(row.cv_document)
        return InputVersion(
            version=row.version,
            imported_at=row.imported_at,
            source_hash=row.source_hash,
            cv_document=cv_document,
            claim_set=derive_claims(cv_document),
            profile=Profile.model_validate_json(row.profile),
            voice_samples=_VOICE.validate_json(row.voice_samples),
        )
    except ValidationError as err:
        raise StoreError(_ROW_INVALID) from err


class StoreInputs:
    """Reads and appends CV versions, and keeps the claims' ``required`` flags."""

    def __init__(self, sessions: StoreSessions, *, clock: Clock = _system_clock) -> None:
        """Bind the repository to the store's sessions.

        Args:
            sessions: The :class:`StoreSessions` whose unit of work reads and writes.
            clock: Returns the current UTC time, for ``imported_at`` and ``updated_at``.
        """
        self._sessions = sessions
        self._clock = clock

    def add_version(self, new: NewInputVersion) -> AddOutcome:
        """Add ``new`` as the next version, unless its source hash equals the current one's.

        Raises:
            StoreUnavailable: The database could not be read or written.
            StoreError: Any other failure; nothing was written.
        """
        try:
            with self._sessions.unit_of_work(immediate=True) as uow:  # the write lock first
                session = uow.session
                latest = session.scalars(_latest()).first()
                if latest is not None and latest.source_hash == new.source_hash:
                    return AddOutcome(version=to_version(latest), created=False)
                number = (latest.version if latest is not None else 0) + 1
                row = InputVersionRow(
                    id=str(uuid7()),
                    version=number,
                    imported_at=format_timestamp(self._clock()),
                    source_hash=new.source_hash,
                    cv_document=new.cv_document.model_dump_json(),
                    claim_set=new.claim_set.model_dump_json(),
                    profile=new.profile.model_dump_json(),
                    voice_samples=_VOICE.dump_json(new.voice_samples).decode(),
                )
                session.add(row)
                session.flush()
                version = to_version(row)
                uow.commit()
                return AddOutcome(version=version, created=True)
        except StoreError:
            raise
        except OperationalError as err:
            raise StoreUnavailable(_WRITE_FAILED) from err
        except SQLAlchemyError as err:
            raise StoreError(_WRITE_FAILED) from err

    def current(self) -> InputVersion | None:
        """The latest version, or ``None`` before the first import."""
        return self._read_one(_latest())

    def get(self, version: int) -> InputVersion | None:
        """Version ``version``, or ``None`` when there is no such version."""
        return self._read_one(select(InputVersionRow).where(InputVersionRow.version == version))

    def current_version(self) -> int | None:
        """The latest version number, without reading the documents; for the gate."""
        try:
            with self._sessions.unit_of_work() as uow:
                found = uow.session.scalar(select(func.max(InputVersionRow.version)))
                return None if found is None else int(found)
        except StoreError:
            raise
        except OperationalError as err:
            raise StoreUnavailable(_READ_FAILED) from err
        except SQLAlchemyError as err:
            raise StoreError(_READ_FAILED) from err

    def set_required(self, fingerprint: str, required: bool) -> None:
        """Set the flag of ``fingerprint`` in one upsert, so concurrent first sets cannot race."""
        now = format_timestamp(self._clock())
        upsert = (
            sqlite_insert(ClaimRequirementRow)
            .values(fingerprint=fingerprint, required=required, updated_at=now)
            .on_conflict_do_update(
                index_elements=[ClaimRequirementRow.fingerprint],
                set_={"required": required, "updated_at": now},
            )
        )
        try:
            with self._sessions.unit_of_work() as uow:
                uow.session.execute(upsert)
                uow.commit()
        except StoreError:
            raise
        except OperationalError as err:
            raise StoreUnavailable(_WRITE_FAILED) from err
        except SQLAlchemyError as err:
            raise StoreError(_WRITE_FAILED) from err

    def requirements(self) -> dict[str, bool]:
        """Every flag set so far, by fingerprint."""
        try:
            with self._sessions.unit_of_work() as uow:
                rows = uow.session.scalars(select(ClaimRequirementRow))
                return {row.fingerprint: bool(row.required) for row in rows}
        except StoreError:
            raise
        except OperationalError as err:
            raise StoreUnavailable(_READ_FAILED) from err
        except SQLAlchemyError as err:
            raise StoreError(_READ_FAILED) from err

    def _read_one(self, statement: Select[tuple[InputVersionRow]]) -> InputVersion | None:
        try:
            with self._sessions.unit_of_work() as uow:
                row = uow.session.scalars(statement).first()
                return None if row is None else to_version(row)
        except StoreError:
            raise
        except OperationalError as err:
            raise StoreUnavailable(_READ_FAILED) from err
        except SQLAlchemyError as err:
            raise StoreError(_READ_FAILED) from err


def _latest() -> Select[tuple[InputVersionRow]]:
    """Select the row with the highest version."""
    return select(InputVersionRow).order_by(InputVersionRow.version.desc()).limit(1)


# mypy --strict checks here that the store satisfies the port.
_INPUTS_PORT: Final[type[InputsRepository]] = StoreInputs
