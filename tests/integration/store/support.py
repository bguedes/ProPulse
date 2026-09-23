"""Shared helpers for the store tests: throwaway tables, a statement spy, readers, aged rows.

The store owns no domain table until later stories, so the tests define their own.
"""

from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta

from sqlalchemy import Engine, String, func, select, text
from sqlalchemy.orm import DeclarativeBase, Mapped, Session, mapped_column

from propulse.adapters.store.audit_log import AuditLogRow, to_row
from propulse.domain.components import Component
from propulse.domain.ids import uuid7
from propulse.observability import AuditEntry, format_timestamp

MARKER = "PROPULSE-PLAINTEXT-MARKER-7f3a9c"


class Base(DeclarativeBase):
    """Throwaway metadata for the store tests."""


class Note(Base):
    """A stand-in domain row."""

    __tablename__ = "note"

    id: Mapped[int] = mapped_column(primary_key=True)
    body: Mapped[str] = mapped_column(String(200))


class Trail(Base):
    """A stand-in audit row."""

    __tablename__ = "trail"

    id: Mapped[int] = mapped_column(primary_key=True)
    event: Mapped[str] = mapped_column(String(200))


@dataclass
class StatementSpy:
    """Records, per DBAPI connection opened, every statement SQLite executed on it."""

    connections: list[list[str]] = field(default_factory=list)


def is_key_pragma(statement: str) -> bool:
    return statement.strip().upper().startswith("PRAGMA KEY")


def write_note(engine: Engine, body: str) -> None:
    with Session(engine) as session:
        session.add(Note(body=body))
        session.commit()


def note_bodies(engine: Engine) -> list[str]:
    with Session(engine) as session:
        return list(session.scalars(select(Note.body).order_by(Note.id)))


def trail_events(engine: Engine) -> list[str]:
    with Session(engine) as session:
        return list(session.scalars(select(Trail.event).order_by(Trail.id)))


def note_count(engine: Engine) -> int:
    with Session(engine) as session:
        return session.scalar(select(func.count()).select_from(Note)) or 0


def aged_entry(days: int, **fields: object) -> AuditEntry:
    """An entry timestamped ``days`` ago; ``fields`` override the envelope's defaults."""
    moment = datetime.now(UTC) - timedelta(days=days)
    defaults: dict[str, object] = {
        "id": uuid7(),
        "timestamp": format_timestamp(moment),
        "component": Component.STORE,
        "level": "info",
        "event": "test.aged",
        "actor": "system",
    }
    return AuditEntry.model_validate({**defaults, **fields})


def insert_aged(engine: Engine, days: int, entry: AuditEntry | None = None) -> str:
    """Insert one row, by raw SQL, as if SQLite had written it ``days`` ago; return its id.

    ``inserted_at`` is otherwise set only by SQLite, so raw SQL is the one way to backdate it.
    """
    row = to_row(aged_entry(days) if entry is None else entry)
    names = [column.key for column in AuditLogRow.__table__.columns if column.key != "inserted_at"]
    columns = {name: getattr(row, name) for name in names}
    inserted_at = format_timestamp(datetime.now(UTC) - timedelta(days=days))
    all_names = (*columns, "inserted_at")
    listed = ", ".join(all_names)
    placeholders = ", ".join(f":{name}" for name in all_names)
    with engine.begin() as connection:
        connection.execute(
            text(f"INSERT INTO audit_log ({listed}) VALUES ({placeholders})"),
            {**columns, "inserted_at": inserted_at},
        )
    return str(columns["id"])
