"""Scores record the text they judged: ``offer_scores.text_hash`` (quick fix QF-2).

``text_hash`` is ``TEXT NULL``: the short hash of the Offer's title, company, location, snippet
and description as scored (:func:`propulse.domain.scorable.text_hash`). A Score whose hash no
longer matches the Offer's text, a guess on a snippet before a hydration, is stale: it is not
shown, and the scoring sweep scores the Offer again. Every row stored before this revision
keeps ``NULL``. Adding a column leaves the append-only triggers of ``0007`` in place.

``downgrade`` drops the column only while no row carries a hash; otherwise it refuses.

Revision ID: 0030
Revises: 0029
Create Date: 2026-10-04
"""

from collections.abc import Sequence
from typing import Final

import sqlalchemy as sa
from alembic import op

revision: str = "0030"
down_revision: str | None = "0029"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

TABLE: Final = "offer_scores"
COLUMN: Final = "text_hash"
DOWNGRADE_REFUSED: Final = "offer_scores holds text hashes: refusing to drop them in a downgrade"


def upgrade() -> None:
    """Add ``text_hash``, ``NULL`` for every stored Score."""
    op.add_column(TABLE, sa.Column(COLUMN, sa.Text(), nullable=True))


def downgrade() -> None:
    """Drop the column; refuse while any Score carries a hash.

    Raises:
        RuntimeError: At least one row holds a hash; nothing was dropped.
    """
    held = op.get_bind().execute(
        sa.select(sa.func.count())
        .select_from(sa.table(TABLE, sa.column(COLUMN)))
        .where(sa.column(COLUMN).is_not(None))
    )
    if held.scalar_one():
        raise RuntimeError(DOWNGRADE_REFUSED)
    op.drop_column(TABLE, COLUMN)
