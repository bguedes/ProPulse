"""The Offers' text as the sweeps need it, without loading every description (quick fix QF-2).

:func:`text_rows` reads each Offer's title, company, location and snippet, and whether its
description is present, decided in SQL (``description IS NULL OR trim(description) = ''``), so
no description is loaded. Only an undescribed row can have too little text to score
(:func:`is_thin`); the Python rule runs on those rows only. :func:`descriptions` loads the
descriptions of the few Offers that need one, in chunks. A hidden Offer (quick fix QF-1) is
never a text row, so neither the scoring sweep nor resolution ever picks it.
"""

from collections.abc import Collection, Mapping
from dataclasses import dataclass
from types import MappingProxyType
from typing import Final

from sqlalchemy import Select, case, func, or_, select
from sqlalchemy.orm import Session

from propulse.adapters.store.offers import VISIBLE, OfferRow
from propulse.domain.scorable import text_hash_of, text_is_insufficient

CHUNK: Final = 500
"""Ids per ``IN`` list: below SQLite's bound-parameter limit."""
_WHITESPACE: Final = " \t\r\n"
_BLANK: Final = or_(
    OfferRow.description.is_(None), func.trim(OfferRow.description, _WHITESPACE) == ""
)


@dataclass(frozen=True)
class TextRow:
    """One Offer's text, its description reduced to whether it is present.

    Attributes:
        id: The Offer's id, as stored.
        title: The job title.
        company: The hiring company.
        location: The location, when stated.
        snippet: The source's excerpt.
        described: Whether a non-blank description is stored.
    """

    id: str
    title: str
    company: str
    location: str | None
    snippet: str
    described: bool


def _statement() -> Select[tuple[str, str, str, str | None, str, bool]]:
    described = case((_BLANK, False), else_=True)
    return (
        select(
            OfferRow.id,
            OfferRow.title,
            OfferRow.company,
            OfferRow.location,
            OfferRow.snippet,
            described,
        )
        .where(VISIBLE)
        .order_by(OfferRow.display_no)
    )


def text_rows(session: Session) -> list[TextRow]:
    """Every visible Offer's :class:`TextRow`, in stored order; no description is loaded."""
    return [
        TextRow(row[0], row[1], row[2], row[3], row[4], bool(row[5]))
        for row in session.execute(_statement())
    ]


def is_thin(row: TextRow) -> bool:
    """Whether ``row`` has no description and too little snippet text to be scored."""
    return not row.described and text_is_insufficient(
        title=row.title,
        company=row.company,
        location=row.location,
        snippet=row.snippet,
        description=None,
    )


def descriptions(session: Session, ids: Collection[str]) -> Mapping[str, str | None]:
    """The stored descriptions of ``ids``, by id, read in chunks."""
    wanted = sorted(ids)
    found: dict[str, str | None] = {}
    for start in range(0, len(wanted), CHUNK):
        chunk = wanted[start : start + CHUNK]
        rows = session.execute(
            select(OfferRow.id, OfferRow.description).where(OfferRow.id.in_(chunk))
        )
        found.update({row[0]: row[1] for row in rows})
    return MappingProxyType(found)


def row_text_hash(row: TextRow, description: str | None) -> str:
    """:func:`propulse.domain.scorable.text_hash_of` ``row`` with its ``description``."""
    return text_hash_of(
        title=row.title,
        company=row.company,
        location=row.location,
        snippet=row.snippet,
        description=description if row.described else None,
    )
