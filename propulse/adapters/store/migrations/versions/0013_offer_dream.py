"""Offers carry Bruno's dream flag: ``offers.is_dream`` (story 2.6).

``is_dream`` is ``INTEGER NOT NULL DEFAULT 0`` with a ``CHECK`` holding it to ``0`` or ``1``:
``1`` when Bruno filed the Offer as a dream role. Every stored Offer starts at ``0``.

``downgrade`` drops the column only while no Offer is a dream; otherwise it refuses, so no flag
Bruno set is lost.

Revision ID: 0013
Revises: 0012
Create Date: 2026-09-25
"""

from collections.abc import Sequence
from typing import Final

import sqlalchemy as sa
from alembic import op

revision: str = "0013"
down_revision: str | None = "0012"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

TABLE: Final = "offers"
COLUMN: Final = "is_dream"
DOWNGRADE_REFUSED: Final = "offers holds dream flags: refusing to drop them in a downgrade"


def upgrade() -> None:
    """Add ``is_dream``, 0 or 1, 0 for every stored Offer."""
    # A column CHECK, which SQLite accepts in ADD COLUMN; op.add_column would not render it.
    op.execute(
        f"ALTER TABLE {TABLE} ADD COLUMN {COLUMN} INTEGER NOT NULL DEFAULT 0 "
        f"CONSTRAINT ck_offers_is_dream CHECK ({COLUMN} IN (0, 1))"
    )


def downgrade() -> None:
    """Drop the column; refuse while any Offer is a dream.

    Raises:
        RuntimeError: At least one Offer is flagged; nothing was dropped.
    """
    held = op.get_bind().execute(
        sa.select(sa.func.count())
        .select_from(sa.table(TABLE, sa.column(COLUMN)))
        .where(sa.column(COLUMN) != 0)
    )
    if held.scalar_one():
        raise RuntimeError(DOWNGRADE_REFUSED)
    op.drop_column(TABLE, COLUMN)
