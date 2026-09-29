"""Adaptations carry their tone flags: ``adaptations.tone_violations`` (story 3.5).

``tone_violations`` is ``TEXT NOT NULL DEFAULT '[]'``: a JSON list of ``{"rule", "phrase",
"detail"}`` objects, the tone gate's violations on an adaptation stored after every attempt
passed the claim check but none the tone gate. Every adaptation stored before this revision
reads back as ``[]``: none was tone-checked, and none is flagged.

Adding a column leaves the append-only triggers of ``0009`` in place: they name no column, and
``ALTER TABLE ... ADD COLUMN`` is not a data change they guard.

``downgrade`` drops the column only while every value is ``'[]'``; otherwise it refuses, so no
flag is lost.

Revision ID: 0017
Revises: 0016
Create Date: 2026-09-29
"""

from collections.abc import Sequence
from typing import Final

import sqlalchemy as sa
from alembic import op

revision: str = "0017"
down_revision: str | None = "0016"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

TABLE: Final = "adaptations"
COLUMN: Final = "tone_violations"
EMPTY: Final = "[]"
DOWNGRADE_REFUSED: Final = "adaptations holds tone flags: refusing to drop them in a downgrade"


def upgrade() -> None:
    """Add ``tone_violations``, ``'[]'`` for every stored adaptation."""
    op.add_column(
        TABLE,
        sa.Column(COLUMN, sa.Text(), nullable=False, server_default=sa.text(f"'{EMPTY}'")),
    )


def downgrade() -> None:
    """Drop the column; refuse while any adaptation holds a tone flag.

    Raises:
        RuntimeError: At least one adaptation is flagged; nothing was dropped.
    """
    held = op.get_bind().execute(
        sa.select(sa.func.count())
        .select_from(sa.table(TABLE, sa.column(COLUMN)))
        .where(sa.column(COLUMN) != EMPTY)
    )
    if held.scalar_one():
        raise RuntimeError(DOWNGRADE_REFUSED)
    op.drop_column(TABLE, COLUMN)
