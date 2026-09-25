"""Watcher runs name their offending digests: ``watcher_runs.offending_digests`` (story 2.3a).

The nullable TEXT column holds, for a run that met digests whose format changed, a JSON list of
``{"sent_at", "cards", "unparsed"}`` objects: each digest's ``Date`` header (UTC ISO-8601, or
``null``) and its counts. It is ``NULL`` for any other run. No subject, title or URL is stored.

Adding a column leaves the append-only triggers of ``0010`` in place: they name no column.

``downgrade`` drops the column only while every value is ``NULL``; otherwise it refuses, so no
recorded digest is lost.

Revision ID: 0011
Revises: 0010
Create Date: 2026-09-25
"""

from collections.abc import Sequence
from typing import Final

import sqlalchemy as sa
from alembic import op

revision: str = "0011"
down_revision: str | None = "0010"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

TABLE: Final = "watcher_runs"
COLUMN: Final = "offending_digests"
DOWNGRADE_REFUSED: Final = (
    "watcher_runs holds offending digests: refusing to drop them in a downgrade"
)


def upgrade() -> None:
    """Add the nullable ``offending_digests`` column."""
    op.add_column(TABLE, sa.Column(COLUMN, sa.Text(), nullable=True))


def downgrade() -> None:
    """Drop the column; refuse while any run holds a value in it.

    Raises:
        RuntimeError: At least one run names offending digests; nothing was dropped.
    """
    held = op.get_bind().execute(
        sa.select(sa.func.count())
        .select_from(sa.table(TABLE, sa.column(COLUMN)))
        .where(sa.column(COLUMN).is_not(None))
    )
    if held.scalar_one():
        raise RuntimeError(DOWNGRADE_REFUSED)
    op.drop_column(TABLE, COLUMN)
