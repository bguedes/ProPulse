"""The answers store: ``answer_drafts`` and ``answer_edits`` (story 3.8).

:class:`StoreAnswerDrafts` implements :class:`propulse.ports.answers.AnswerDraftRepository` on
the domain unit of work. Rows are append-only (migration ``0020`` triggers), one per drafting
run; the answers, each with its flags, are one JSON list. An Offer's latest row, by creation
time then id, is its current draft.

:class:`StoreAnswerEdits` implements :class:`propulse.ports.answers.AnswerEditRepository`:
Bruno's edits, one row per Application and field (a unique index of ``0020``), overwritten by
the next edit of that field and deleted when he clears it.
"""

from collections.abc import Callable
from datetime import UTC, datetime
from typing import Final
from uuid import UUID

from pydantic import TypeAdapter, ValidationError
from sqlalchemy import ForeignKey, Integer, Select, Text, select
from sqlalchemy.exc import OperationalError, SQLAlchemyError
from sqlalchemy.orm import Mapped, mapped_column

from propulse.adapters.store.audit_log import StoreBase
from propulse.adapters.store.sessions import StoreSessions
from propulse.domain.answers import AnswerDraft, AnswerEdit, DraftedAnswer, NewAnswerDraft
from propulse.domain.ids import uuid7
from propulse.observability import format_timestamp
from propulse.ports.answers import AnswerDraftRepository, AnswerEditRepository
from propulse.ports.errors import StoreError, StoreUnavailable

type Clock = Callable[[], datetime]

_READ_FAILED: Final = "the store failed to read the answer drafts"
_WRITE_FAILED: Final = "the store failed to write the answer draft"
_ROW_INVALID: Final = "an answer_drafts row could not be read back"
_EDITS_READ_FAILED: Final = "the store failed to read the answer edits"
_EDIT_WRITE_FAILED: Final = "the store failed to write the answer edit"
_EDIT_INVALID: Final = "an answer_edits row could not be read back"
_ANSWERS: Final = TypeAdapter(tuple[DraftedAnswer, ...])
_LABELS: Final = TypeAdapter(tuple[str, ...])


class AnswerDraftRow(StoreBase):
    """One ``answer_drafts`` row."""

    __tablename__ = "answer_drafts"

    id: Mapped[str] = mapped_column(Text, primary_key=True)
    offer_id: Mapped[str] = mapped_column(Text, ForeignKey("offers.id"))
    run_key: Mapped[str] = mapped_column(Text, unique=True)
    cache_key: Mapped[str] = mapped_column(Text)
    target_language: Mapped[str] = mapped_column(Text)
    prompt_version: Mapped[str] = mapped_column(Text)
    answers: Mapped[str] = mapped_column(Text)
    drafted_fields: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[str] = mapped_column(Text)


class AnswerEditRow(StoreBase):
    """One ``answer_edits`` row."""

    __tablename__ = "answer_edits"

    id: Mapped[str] = mapped_column(Text, primary_key=True)
    application_id: Mapped[str] = mapped_column(Text, ForeignKey("applications.id"))
    field: Mapped[str] = mapped_column(Text)
    text: Mapped[str] = mapped_column(Text)
    updated_at: Mapped[str] = mapped_column(Text)
    char_budget: Mapped[int | None] = mapped_column(Integer, nullable=True)


def _system_clock() -> datetime:
    return datetime.now(UTC)


def to_draft(row: AnswerDraftRow) -> AnswerDraft:
    """Rebuild the stored draft from ``row``.

    Raises:
        StoreError: The row does not hold a valid draft. The message names no content.
    """
    try:
        return AnswerDraft(
            run_key=row.run_key,
            cache_key=row.cache_key,
            offer_id=UUID(row.offer_id),
            target_language=row.target_language,  # validated by the model
            prompt_version=row.prompt_version,
            answers=_ANSWERS.validate_json(row.answers),
            drafted=None
            if row.drafted_fields is None
            else _LABELS.validate_json(row.drafted_fields),
            created_at=row.created_at,
        )
    except (ValidationError, ValueError) as err:
        raise StoreError(_ROW_INVALID) from err


def to_edit(row: AnswerEditRow) -> AnswerEdit:
    """Rebuild the stored edit from ``row``.

    Raises:
        StoreError: The row does not hold a valid edit. The message names no content.
    """
    try:
        return AnswerEdit(
            application_id=UUID(row.application_id),
            field=row.field,
            text=row.text,
            updated_at=row.updated_at,
            char_budget=row.char_budget,
        )
    except (ValidationError, ValueError) as err:
        raise StoreError(_EDIT_INVALID) from err


class StoreAnswerDrafts:
    """Appends drafting runs and reads each Offer's latest."""

    def __init__(self, sessions: StoreSessions, *, clock: Clock = _system_clock) -> None:
        """Bind the repository to the store's sessions.

        Args:
            sessions: The :class:`StoreSessions` whose unit of work reads and writes.
            clock: Returns the current UTC time, for ``created_at``.
        """
        self._sessions = sessions
        self._clock = clock

    def add(self, draft: NewAnswerDraft) -> AnswerDraft:
        """Append ``draft``, dated now.

        Raises:
            StoreUnavailable: The database could not be written.
            StoreError: Any other failure, a run key already stored included; nothing was
                written.
        """
        row = AnswerDraftRow(
            id=str(uuid7()),
            offer_id=str(draft.offer_id),
            run_key=draft.run_key,
            cache_key=draft.cache_key,
            target_language=draft.target_language,
            prompt_version=draft.prompt_version,
            answers=_ANSWERS.dump_json(draft.answers).decode("utf-8"),
            drafted_fields=(
                None if draft.drafted is None else _LABELS.dump_json(draft.drafted).decode("utf-8")
            ),
            created_at=format_timestamp(self._clock()),
        )
        try:
            with self._sessions.unit_of_work() as uow:
                uow.session.add(row)
                uow.session.flush()
                stored = to_draft(row)
                uow.commit()
                return stored
        except StoreError:
            raise
        except OperationalError as err:
            raise StoreUnavailable(_WRITE_FAILED) from err
        except SQLAlchemyError as err:
            raise StoreError(_WRITE_FAILED) from err

    def latest_cached(self, cache_key: str) -> AnswerDraft | None:
        """The latest row whose cache key is ``cache_key``, or ``None``."""
        return self._latest(select(AnswerDraftRow).where(AnswerDraftRow.cache_key == cache_key))

    def current(self, offer_id: UUID) -> AnswerDraft | None:
        """The Offer's latest row, or ``None``."""
        return self._latest(select(AnswerDraftRow).where(AnswerDraftRow.offer_id == str(offer_id)))

    def _latest(self, statement: Select[tuple[AnswerDraftRow]]) -> AnswerDraft | None:
        newest = statement.order_by(
            AnswerDraftRow.created_at.desc(), AnswerDraftRow.id.desc()
        ).limit(1)
        try:
            with self._sessions.unit_of_work() as uow:
                row = uow.session.scalars(newest).first()
                return None if row is None else to_draft(row)
        except StoreError:
            raise
        except OperationalError as err:
            raise StoreUnavailable(_READ_FAILED) from err
        except SQLAlchemyError as err:
            raise StoreError(_READ_FAILED) from err


class StoreAnswerEdits:
    """Bruno's edits: one current row per Application and field."""

    def __init__(self, sessions: StoreSessions, *, clock: Clock = _system_clock) -> None:
        """Bind the repository to the store's sessions.

        Args:
            sessions: The :class:`StoreSessions` whose unit of work reads and writes.
            clock: Returns the current UTC time, for ``updated_at``.
        """
        self._sessions = sessions
        self._clock = clock

    def for_application(self, application_id: UUID) -> tuple[AnswerEdit, ...]:
        """Every current edit of the Application, by field."""
        statement = (
            select(AnswerEditRow)
            .where(AnswerEditRow.application_id == str(application_id))
            .order_by(AnswerEditRow.field)
        )
        try:
            with self._sessions.unit_of_work() as uow:
                return tuple(to_edit(row) for row in uow.session.scalars(statement))
        except StoreError:
            raise
        except OperationalError as err:
            raise StoreUnavailable(_EDITS_READ_FAILED) from err
        except SQLAlchemyError as err:
            raise StoreError(_EDITS_READ_FAILED) from err

    def put(
        self, application_id: UUID, field: str, text: str, *, char_budget: int | None = None
    ) -> AnswerEdit:
        """Store ``text`` as the field's current edit, dated now, over any earlier one.

        ``char_budget`` is the question's budget as he wrote it (story 9.2).

        Raises:
            StoreUnavailable: The database could not be written.
            StoreError: Any other failure (an unknown Application included); nothing was
                written.
        """
        now = format_timestamp(self._clock())
        try:
            with self._sessions.unit_of_work(immediate=True) as uow:
                row = uow.session.scalars(self._one(application_id, field)).first()
                if row is None:
                    row = AnswerEditRow(
                        id=str(uuid7()),
                        application_id=str(application_id),
                        field=field,
                        text=text,
                        updated_at=now,
                        char_budget=char_budget,
                    )
                    uow.session.add(row)
                else:
                    row.text = text
                    row.updated_at = now
                    row.char_budget = char_budget
                uow.session.flush()
                stored = to_edit(row)
                uow.commit()
                return stored
        except StoreError:
            raise
        except OperationalError as err:
            raise StoreUnavailable(_EDIT_WRITE_FAILED) from err
        except SQLAlchemyError as err:
            raise StoreError(_EDIT_WRITE_FAILED) from err

    def clear(self, application_id: UUID, field: str) -> bool:
        """Remove the field's edit; whether there was one."""
        try:
            with self._sessions.unit_of_work(immediate=True) as uow:
                row = uow.session.scalars(self._one(application_id, field)).first()
                if row is None:
                    return False
                uow.session.delete(row)
                uow.commit()
                return True
        except StoreError:
            raise
        except OperationalError as err:
            raise StoreUnavailable(_EDIT_WRITE_FAILED) from err
        except SQLAlchemyError as err:
            raise StoreError(_EDIT_WRITE_FAILED) from err

    @staticmethod
    def _one(application_id: UUID, field: str) -> Select[tuple[AnswerEditRow]]:
        return select(AnswerEditRow).where(
            AnswerEditRow.application_id == str(application_id), AnswerEditRow.field == field
        )


# mypy --strict checks here that the stores satisfy the ports.
_DRAFTS_PORT: Final[type[AnswerDraftRepository]] = StoreAnswerDrafts
_EDITS_PORT: Final[type[AnswerEditRepository]] = StoreAnswerEdits
