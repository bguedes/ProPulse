"""Offers hidden from every list, and shown again: ``hidden_offers`` (quick fix QF-1).

One row is one marker on one Offer: ``id`` (UUIDv7, so the latest marker of an Offer is its
highest id), ``offer_id``, ``action`` (``hidden`` or ``unhidden``, checked), ``reason``
(``digest_chrome``, checked: the Offer's title and company are lines of a digest's own layout)
and ``recorded_at``. An Offer is hidden while its latest marker is ``hidden``. The Offer row is
never deleted nor changed and its deduplication keys still apply; every list query leaves a
hidden Offer out, while a look-up by id or number still finds it.

Triggers make the table append-only against data changes (DML), like ``0032``: ``BEFORE
UPDATE``, ``BEFORE DELETE`` and ``BEFORE INSERT`` on an existing id always abort. The abort
messages are shared with the engine, which maps exactly these onto
``HiddenOffersAppendOnlyViolation``.

This revision only creates the table; the one-time boot sweep that hides stored chrome Offers
runs after the migrations and records in ``settings`` that it ran.

``downgrade`` refuses while the table holds a row.

Revision ID: 0033
Revises: 0032
Create Date: 2026-10-05
"""

from collections.abc import Sequence
from typing import Final

import sqlalchemy as sa
from alembic import op

from propulse.adapters.store.append_only import (
    HIDDEN_ACTION_CHECK,
    HIDDEN_OFFERS_DELETE_REJECTED,
    HIDDEN_OFFERS_REPLACE_REJECTED,
    HIDDEN_OFFERS_UPDATE_REJECTED,
    HIDDEN_REASON_CHECK,
)

revision: str = "0033"
down_revision: str | None = "0032"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

TABLE: Final = "hidden_offers"
INDEX: Final = "ix_hidden_offers_offer_id_id"
DOWNGRADE_REFUSED: Final = "{table} holds rows: refusing to drop it in a downgrade"
TRIGGERS: Final = {
    f"{TABLE}_no_update": (
        f"CREATE TRIGGER {TABLE}_no_update BEFORE UPDATE ON {TABLE} "
        f"BEGIN SELECT RAISE(ABORT, '{HIDDEN_OFFERS_UPDATE_REJECTED}'); END"
    ),
    f"{TABLE}_no_delete": (
        f"CREATE TRIGGER {TABLE}_no_delete BEFORE DELETE ON {TABLE} "
        f"BEGIN SELECT RAISE(ABORT, '{HIDDEN_OFFERS_DELETE_REJECTED}'); END"
    ),
    f"{TABLE}_no_replace": (
        f"CREATE TRIGGER {TABLE}_no_replace BEFORE INSERT ON {TABLE} "
        f"WHEN EXISTS (SELECT 1 FROM {TABLE} WHERE id = NEW.id) "
        f"BEGIN SELECT RAISE(ABORT, '{HIDDEN_OFFERS_REPLACE_REJECTED}'); END"
    ),
}


def upgrade() -> None:
    """Create the table, its index and its append-only triggers."""
    op.create_table(
        TABLE,
        sa.Column("id", sa.Text(), primary_key=True),
        sa.Column("offer_id", sa.Text(), sa.ForeignKey("offers.id"), nullable=False),
        sa.Column("action", sa.Text(), nullable=False),
        sa.Column("reason", sa.Text(), nullable=False),
        sa.Column("recorded_at", sa.Text(), nullable=False),
        sa.CheckConstraint(HIDDEN_ACTION_CHECK, name="ck_hidden_offers_action"),
        sa.CheckConstraint(HIDDEN_REASON_CHECK, name="ck_hidden_offers_reason"),
    )
    op.create_index(INDEX, TABLE, ["offer_id", "id"])
    for statement in TRIGGERS.values():
        op.execute(statement)


def downgrade() -> None:
    """Drop the table; refuse while it holds a row.

    Raises:
        RuntimeError: The table holds at least one row; nothing was dropped.
    """
    stored = op.get_bind().execute(sa.select(sa.func.count()).select_from(sa.table(TABLE)))
    if int(stored.scalar_one()):
        raise RuntimeError(DOWNGRADE_REFUSED.format(table=TABLE))
    for name in TRIGGERS:
        op.execute(f"DROP TRIGGER IF EXISTS {name}")
    op.drop_index(INDEX, table_name=TABLE)
    op.drop_table(TABLE)
