"""The observed field lists (story 6.4): ``observed_forms``, append-only.

:class:`StoreObservedForms` implements
:class:`propulse.ports.observed_forms.ObservedFormRepository`: :meth:`~StoreObservedForms.add`
appends one row per storable read, keyed by the ATS type, the employer and the form;
:meth:`~StoreObservedForms.latest` answers the key's highest id, and
:meth:`~StoreObservedForms.form_of` the stored controls of one read (story 6.5). A row is never
changed nor deleted (migration ``0034``'s triggers).
"""

from typing import Final
from uuid import UUID

from pydantic import ValidationError
from sqlalchemy import Boolean, ForeignKey, Text, select
from sqlalchemy.exc import OperationalError, SQLAlchemyError
from sqlalchemy.orm import Mapped, mapped_column

from propulse.adapters.store.audit_log import StoreBase
from propulse.adapters.store.sessions import StoreSessions
from propulse.domain.ats import AtsTarget
from propulse.domain.driver import ObservedForm
from propulse.domain.form_keys import FormKey
from propulse.domain.ids import uuid7
from propulse.domain.observed_fields import stored_form
from propulse.ports.errors import StoreError, StoreUnavailable
from propulse.ports.observed_forms import ObservedFormRepository

_READ_FAILED: Final = "the store failed to read the observed field lists"
_WRITE_FAILED: Final = "the store failed to write an observed field list"
_ROW_INVALID: Final = "an observed_forms row could not be read back"


class ObservedFormRow(StoreBase):
    """One ``observed_forms`` row: one storable read of one form (story 6.4)."""

    __tablename__ = "observed_forms"

    id: Mapped[str] = mapped_column(Text, primary_key=True)
    ats: Mapped[str] = mapped_column(Text)
    employer: Mapped[str] = mapped_column(Text)
    form: Mapped[str] = mapped_column(Text)
    host: Mapped[str] = mapped_column(Text)
    observed_at: Mapped[str] = mapped_column(Text)
    offer_id: Mapped[str] = mapped_column(Text, ForeignKey("offers.id"))
    field_list: Mapped[str] = mapped_column(Text)
    controls: Mapped[str] = mapped_column(Text)
    controls_truncated: Mapped[bool] = mapped_column(Boolean)


class StoreObservedForms:
    """Appends and reads the observed field lists."""

    def __init__(self, sessions: StoreSessions) -> None:
        """Bind the repository to the store's sessions.

        Args:
            sessions: The store's sessions.
        """
        self._sessions = sessions

    def add(self, key: FormKey, *, offer_id: UUID, target: AtsTarget, form: ObservedForm) -> None:
        """Append ``target`` against ``key``; see the port."""
        row = ObservedFormRow(
            id=str(uuid7()),
            ats=key.ats.value,
            employer=key.employer,
            form=key.form,
            host=form.host,
            observed_at=target.observed_at or "",
            offer_id=str(offer_id),
            field_list=target.model_dump_json(),
            controls=stored_form(form).model_dump_json(),
            controls_truncated=form.controls_truncated,
        )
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

    def history(self, key: FormKey) -> tuple[AtsTarget, ...]:
        """Every observed list of ``key``, oldest first; see the port."""
        statement = (
            select(ObservedFormRow.field_list)
            .where(
                ObservedFormRow.ats == key.ats.value,
                ObservedFormRow.employer == key.employer,
                ObservedFormRow.form == key.form,
            )
            .order_by(ObservedFormRow.id)
        )
        try:
            with self._sessions.unit_of_work() as uow:
                stored = list(uow.session.scalars(statement))
            return tuple(AtsTarget.model_validate_json(row) for row in stored)
        except ValidationError as err:
            raise StoreError(_ROW_INVALID) from err
        except OperationalError as err:
            raise StoreUnavailable(_READ_FAILED) from err
        except SQLAlchemyError as err:
            raise StoreError(_READ_FAILED) from err

    def latest(self, key: FormKey) -> AtsTarget | None:
        """The latest observed list of ``key``; see the port."""
        history = self.history(key)
        return history[-1] if history else None

    def form_of(self, key: FormKey, observed_at: str) -> ObservedForm | None:
        """The stored controls of the read of ``key`` at ``observed_at``; see the port."""
        statement = (
            select(ObservedFormRow.controls)
            .where(
                ObservedFormRow.ats == key.ats.value,
                ObservedFormRow.employer == key.employer,
                ObservedFormRow.form == key.form,
                ObservedFormRow.observed_at == observed_at,
            )
            .order_by(ObservedFormRow.id.desc())
            .limit(1)
        )
        try:
            with self._sessions.unit_of_work() as uow:
                stored = uow.session.scalars(statement).first()
            return None if stored is None else ObservedForm.model_validate_json(stored)
        except ValidationError as err:
            raise StoreError(_ROW_INVALID) from err
        except OperationalError as err:
            raise StoreUnavailable(_READ_FAILED) from err
        except SQLAlchemyError as err:
            raise StoreError(_READ_FAILED) from err


# mypy --strict checks here that the store satisfies the port.
_OBSERVED_PORT: Final[type[ObservedFormRepository]] = StoreObservedForms
