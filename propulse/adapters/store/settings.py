"""Bruno's settings: ``settings`` (story 2.5, migration ``0012``).

:class:`StoreSettings` implements :class:`propulse.ports.settings.SettingsRepository` on the
domain unit of work. One row per key, its value a JSON document; a write replaces the row of
its key and stamps ``updated_at``. An update reads, merges and writes in one ``BEGIN IMMEDIATE``
transaction, so two concurrent updates never lose one another.
"""

import json
from collections.abc import Callable, Mapping
from datetime import UTC, datetime
from typing import Final

from pydantic import JsonValue, TypeAdapter, ValidationError
from sqlalchemy import Text
from sqlalchemy.exc import OperationalError, SQLAlchemyError
from sqlalchemy.orm import Mapped, mapped_column

from propulse.adapters.store.audit_log import StoreBase
from propulse.adapters.store.sessions import StoreSessions
from propulse.observability import format_timestamp
from propulse.ports.errors import StoreError, StoreUnavailable
from propulse.ports.settings import SettingsRepository

type Clock = Callable[[], datetime]

_READ_FAILED: Final = "the store failed to read the settings"
_WRITE_FAILED: Final = "the store failed to write the settings"
_ROW_INVALID: Final = "a settings row could not be read back"
_JSON: Final = TypeAdapter[JsonValue](JsonValue)


class SettingRow(StoreBase):
    """One ``settings`` row; the value is JSON text."""

    __tablename__ = "settings"

    key: Mapped[str] = mapped_column(Text, primary_key=True)
    value: Mapped[str] = mapped_column(Text)
    updated_at: Mapped[str] = mapped_column(Text)


def _system_clock() -> datetime:
    return datetime.now(UTC)


class StoreSettings:
    """Reads and replaces Bruno's settings, by key."""

    def __init__(self, sessions: StoreSessions, *, clock: Clock = _system_clock) -> None:
        """Bind the repository to the store's sessions.

        Args:
            sessions: The :class:`StoreSessions` whose unit of work reads and writes.
            clock: Returns the current UTC time, for ``updated_at``.
        """
        self._sessions = sessions
        self._clock = clock

    def _row(self, key: str, value: JsonValue) -> SettingRow:
        return SettingRow(
            key=key,
            value=json.dumps(value, separators=(",", ":"), sort_keys=True),
            updated_at=format_timestamp(self._clock()),
        )

    def read(self, key: str) -> JsonValue | None:
        """The document stored under ``key``, or ``None``.

        Raises:
            StoreUnavailable: The database could not be read.
            StoreError: Any other failure, a row that is not JSON included.
        """
        try:
            with self._sessions.unit_of_work() as uow:
                row = uow.session.get(SettingRow, key)
                value = None if row is None else row.value
        except OperationalError as err:
            raise StoreUnavailable(_READ_FAILED) from err
        except SQLAlchemyError as err:
            raise StoreError(_READ_FAILED) from err
        return None if value is None else _parse(value)

    def write(self, key: str, value: JsonValue) -> None:
        """Store ``value`` under ``key``, replacing the previous document.

        Raises:
            StoreUnavailable: The database could not be written.
            StoreError: Any other failure; nothing was written.
        """
        row = self._row(key, value)
        try:
            with self._sessions.unit_of_work() as uow:
                uow.session.merge(row)
                uow.commit()
        except StoreError:
            raise
        except OperationalError as err:
            raise StoreUnavailable(_WRITE_FAILED) from err
        except SQLAlchemyError as err:
            raise StoreError(_WRITE_FAILED) from err

    def update(
        self, key: str, patch: Mapping[str, JsonValue]
    ) -> tuple[JsonValue | None, dict[str, JsonValue]]:
        """Merge ``patch`` into the object under ``key`` in one ``BEGIN IMMEDIATE`` transaction.

        A missing document, or one that is not a JSON object, is replaced by ``patch``.

        Returns:
            The previous document, or ``None``, and the stored object.

        Raises:
            StoreUnavailable: The database could not be read or written.
            StoreError: Any other failure, a row that is not JSON included; nothing was written.
        """
        try:
            with self._sessions.unit_of_work(immediate=True) as uow:
                row = uow.session.get(SettingRow, key)
                previous = None if row is None else _parse(row.value)
                base = previous if isinstance(previous, dict) else {}
                merged: dict[str, JsonValue] = {**base, **patch}
                uow.session.merge(self._row(key, merged))
                uow.commit()
                return previous, merged
        except StoreError:
            raise
        except OperationalError as err:
            raise StoreUnavailable(_WRITE_FAILED) from err
        except SQLAlchemyError as err:
            raise StoreError(_WRITE_FAILED) from err


def _parse(value: str) -> JsonValue:
    """The JSON document ``value``.

    Raises:
        StoreError: ``value`` is not JSON.
    """
    try:
        return _JSON.validate_json(value)
    except ValidationError as err:
        raise StoreError(_ROW_INVALID) from err


# mypy --strict checks here that the store satisfies the port.
_SETTINGS_PORT: Final[type[SettingsRepository]] = StoreSettings
