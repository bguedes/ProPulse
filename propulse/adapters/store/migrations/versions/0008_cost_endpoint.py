"""The ``cost_ledger`` endpoint: where an ``openai_compatible`` request went (story 2.12).

Adds the nullable ``endpoint`` column: the ``providers.toml`` endpoint of an
``openai_compatible`` request, ``NULL`` for every other provider, for cache hits, and for the
entries written before this revision. The ``cost`` command's by-provider section groups on it.

Adding a column is a schema change (DDL), so the append-only triggers of ``0005`` are untouched
and still reject every update and delete of a row.

``downgrade`` refuses while an entry records an endpoint: dropping the column would forget
where that spend went.

Revision ID: 0008
Revises: 0007
Create Date: 2026-09-24
"""

from collections.abc import Sequence
from typing import Final

import sqlalchemy as sa
from alembic import op

revision: str = "0008"
down_revision: str | None = "0007"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

TABLE: Final = "cost_ledger"
COLUMN: Final = "endpoint"
DOWNGRADE_REFUSED: Final = (
    "cost_ledger records the endpoint of some spend: refusing to drop it in a downgrade"
)


def upgrade() -> None:
    """Add the nullable ``endpoint`` column."""
    op.add_column(TABLE, sa.Column(COLUMN, sa.Text(), nullable=True))


def downgrade() -> None:
    """Drop the column; refuse while any entry records an endpoint.

    Raises:
        RuntimeError: An entry has an endpoint; nothing was dropped.
    """
    ledger = sa.table(TABLE, sa.column(COLUMN))
    recorded = op.get_bind().execute(
        sa.select(sa.func.count()).select_from(ledger).where(ledger.c.endpoint.is_not(None))
    )
    if recorded.scalar_one():
        raise RuntimeError(DOWNGRADE_REFUSED)
    op.drop_column(TABLE, COLUMN)
