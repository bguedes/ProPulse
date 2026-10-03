"""Match decisions: Bruno confirms or rejects the posting found for an Offer (story 8.4b).

``posting_match_decisions``: one row per decision about one resolution candidate for one
Offer: ``id`` (UUIDv7), ``offer_id`` (references ``offers``), ``url`` (the candidate's URL),
``rank`` (its rank in the attempt, 1 to 3), ``run_key`` (the attempt's run key),
``decision`` (``confirmed``, ``rejected`` or ``unreadable``), ``actor`` (``bruno`` or
``system``) and ``decided_at``.

``offers`` is not rebuilt: ``fetched`` is derived on every read, never stored in
``offers.hydration``; confirming stores ``driven``.

Triggers make the table append-only against data changes (DML), like ``0024``: ``BEFORE
UPDATE`` and ``BEFORE DELETE`` always abort, and ``BEFORE INSERT`` aborts on an existing id, so
``INSERT OR REPLACE`` cannot overwrite a row. The abort messages are shared with the engine,
which maps exactly these onto ``PostingMatchDecisionsAppendOnlyViolation``.

``downgrade`` refuses while the table holds a row.

Revision ID: 0025
Revises: 0024
Create Date: 2026-10-03
"""

from collections.abc import Sequence
from typing import Final

import sqlalchemy as sa
from alembic import op

from propulse.adapters.store.append_only import (
    MATCH_DECISIONS_DELETE_REJECTED,
    MATCH_DECISIONS_REPLACE_REJECTED,
    MATCH_DECISIONS_UPDATE_REJECTED,
)

revision: str = "0025"
down_revision: str | None = "0024"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

TABLE: Final = "posting_match_decisions"
OFFER_INDEX: Final = "ix_posting_match_decisions_offer_id"
DOWNGRADE_REFUSED: Final = "posting_match_decisions holds rows: refusing to drop it in a downgrade"
DECISIONS: Final = ("confirmed", "rejected", "unreadable")
ACTORS: Final = ("bruno", "system")
MAX_RANK: Final = 3

TRIGGERS: Final = {
    f"{TABLE}_no_update": (
        f"CREATE TRIGGER {TABLE}_no_update BEFORE UPDATE ON {TABLE} "
        f"BEGIN SELECT RAISE(ABORT, '{MATCH_DECISIONS_UPDATE_REJECTED}'); END"
    ),
    f"{TABLE}_no_delete": (
        f"CREATE TRIGGER {TABLE}_no_delete BEFORE DELETE ON {TABLE} "
        f"BEGIN SELECT RAISE(ABORT, '{MATCH_DECISIONS_DELETE_REJECTED}'); END"
    ),
    f"{TABLE}_no_replace": (
        f"CREATE TRIGGER {TABLE}_no_replace BEFORE INSERT ON {TABLE} "
        f"WHEN EXISTS (SELECT 1 FROM {TABLE} WHERE id = NEW.id) "
        f"BEGIN SELECT RAISE(ABORT, '{MATCH_DECISIONS_REPLACE_REJECTED}'); END"
    ),
}


def _among(values: tuple[str, ...]) -> str:
    return ", ".join(f"'{value}'" for value in values)


def upgrade() -> None:
    """Create the table, its index and its append-only triggers."""
    op.create_table(
        TABLE,
        sa.Column("id", sa.Text(), primary_key=True),
        sa.Column("offer_id", sa.Text(), sa.ForeignKey("offers.id"), nullable=False),
        sa.Column("url", sa.Text(), nullable=False),
        sa.Column("rank", sa.Integer(), nullable=False),
        sa.Column("run_key", sa.Text(), nullable=False),
        sa.Column("decision", sa.Text(), nullable=False),
        sa.Column("actor", sa.Text(), nullable=False),
        sa.Column("decided_at", sa.Text(), nullable=False),
        sa.CheckConstraint(
            f"decision IN ({_among(DECISIONS)})", name="ck_posting_match_decisions_decision"
        ),
        sa.CheckConstraint(f"actor IN ({_among(ACTORS)})", name="ck_posting_match_decisions_actor"),
        sa.CheckConstraint(
            f"rank BETWEEN 1 AND {MAX_RANK}", name="ck_posting_match_decisions_rank"
        ),
    )
    op.create_index(OFFER_INDEX, TABLE, ["offer_id"])
    for statement in TRIGGERS.values():
        op.execute(statement)


def downgrade() -> None:
    """Drop the table; refuse while it holds a row.

    Raises:
        RuntimeError: The table holds at least one row; nothing was dropped.
    """
    stored = op.get_bind().execute(sa.select(sa.func.count()).select_from(sa.table(TABLE)))
    if int(stored.scalar_one()):
        raise RuntimeError(DOWNGRADE_REFUSED)
    for name in TRIGGERS:
        op.execute(f"DROP TRIGGER IF EXISTS {name}")
    op.drop_index(OFFER_INDEX, table_name=TABLE)
    op.drop_table(TABLE)
