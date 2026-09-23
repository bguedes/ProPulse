"""The append-only ``cost_ledger`` table (story 2.2, FR-12, AD-4).

One row per provider request that reported usage, and one per stage-cache hit: ``id``
(UUIDv7), ``occurred_at``, ``month`` (UTC ``YYYY-MM``), ``role``, ``provider`` and ``model``
(``NULL`` for a cache hit), ``run_key``, ``input_tokens``, ``output_tokens``,
``cost_micro_eur`` (an integer, never a float), ``cache_hit_of``, and ``estimated`` (the
request was sent but reported no usage, so its projection was recorded instead). An index on
``month`` serves the month-to-date sum the gateway reads before every cloud request.

Triggers make the table append-only against data changes (DML):

- ``BEFORE UPDATE`` and ``BEFORE DELETE`` always abort;
- ``BEFORE INSERT`` aborts when the id already exists, so ``INSERT OR REPLACE`` cannot
  overwrite an entry behind the delete trigger's back.

The abort messages are shared with the engine, which maps exactly these onto
``CostLedgerAppendOnlyViolation`` (see ``propulse.adapters.store.append_only``).

``downgrade`` refuses while the ledger holds a row: dropping it would forget what was spent.

Revision ID: 0005
Revises: 0004
Create Date: 2026-09-23
"""

from collections.abc import Sequence
from typing import Final

import sqlalchemy as sa
from alembic import op

from propulse.adapters.store.append_only import (
    COST_DELETE_REJECTED,
    COST_REPLACE_REJECTED,
    COST_UPDATE_REJECTED,
)

revision: str = "0005"
down_revision: str | None = "0004"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

TABLE: Final = "cost_ledger"
MONTH_INDEX: Final = "ix_cost_ledger_month"
DOWNGRADE_REFUSED: Final = "cost_ledger holds recorded spend: refusing to drop it in a downgrade"
TRIGGERS: Final = {
    "cost_ledger_no_update": (
        "CREATE TRIGGER cost_ledger_no_update BEFORE UPDATE ON cost_ledger "
        f"BEGIN SELECT RAISE(ABORT, '{COST_UPDATE_REJECTED}'); END"
    ),
    "cost_ledger_no_delete": (
        "CREATE TRIGGER cost_ledger_no_delete BEFORE DELETE ON cost_ledger "
        f"BEGIN SELECT RAISE(ABORT, '{COST_DELETE_REJECTED}'); END"
    ),
    "cost_ledger_no_replace": (
        "CREATE TRIGGER cost_ledger_no_replace BEFORE INSERT ON cost_ledger "
        "WHEN EXISTS (SELECT 1 FROM cost_ledger WHERE id = NEW.id) "
        f"BEGIN SELECT RAISE(ABORT, '{COST_REPLACE_REJECTED}'); END"
    ),
}


def upgrade() -> None:
    """Create the table, its month index and its append-only triggers."""
    op.create_table(
        TABLE,
        sa.Column("id", sa.Text(), primary_key=True),
        sa.Column("occurred_at", sa.Text(), nullable=False),
        sa.Column("month", sa.Text(), nullable=False),
        sa.Column("role", sa.Text(), nullable=False),
        sa.Column("provider", sa.Text(), nullable=True),
        sa.Column("model", sa.Text(), nullable=True),
        sa.Column("run_key", sa.Text(), nullable=True),
        sa.Column("input_tokens", sa.Integer(), nullable=False),
        sa.Column("output_tokens", sa.Integer(), nullable=False),
        sa.Column("cost_micro_eur", sa.Integer(), nullable=False),
        sa.Column("cache_hit_of", sa.Text(), nullable=True),
        sa.Column("estimated", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.CheckConstraint(
            "typeof(cost_micro_eur) = 'integer' AND cost_micro_eur >= 0",
            name="ck_cost_ledger_cost",
        ),
        sa.CheckConstraint(
            "input_tokens >= 0 AND output_tokens >= 0", name="ck_cost_ledger_tokens"
        ),
    )
    op.create_index(MONTH_INDEX, TABLE, ["month"])
    for statement in TRIGGERS.values():
        op.execute(statement)


def downgrade() -> None:
    """Drop the table; refuse while any entry exists.

    Raises:
        RuntimeError: ``cost_ledger`` holds at least one row; nothing was dropped.
    """
    stored = op.get_bind().execute(sa.select(sa.func.count()).select_from(sa.table(TABLE)))
    if stored.scalar_one():
        raise RuntimeError(DOWNGRADE_REFUSED)
    for name in TRIGGERS:
        op.execute(f"DROP TRIGGER IF EXISTS {name}")
    op.drop_index(MONTH_INDEX, table_name=TABLE)
    op.drop_table(TABLE)
