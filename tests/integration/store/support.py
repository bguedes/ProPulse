"""Shared helpers for the store tests: throwaway tables, a statement spy and readers.

The store owns no table until later stories, so the tests define their own.
"""

from dataclasses import dataclass, field

from sqlalchemy import Engine, String, func, select
from sqlalchemy.orm import DeclarativeBase, Mapped, Session, mapped_column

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
